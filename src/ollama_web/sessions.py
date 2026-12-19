"""Persistent session storage for ollama-web."""

from __future__ import annotations

import hmac
import json
import re
import secrets
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any, cast

from .config import settings
from .file_formats import FileFormat, classify_file, decode_text
from .i18n import t
from .tools.helper.pdf import extract_pdf_page

_UUID_HEX_RE = re.compile(r"^[0-9a-f]{32}$")
_REMOTE_SESSION_LIMIT = 100 * 1024 * 1024
_REMOTE_TOTAL_LIMIT = 1024 * 1024 * 1024
_REMOTE_MAX_FILES = 512
_REMOTE_MAX_ALIASES = 32


def _now() -> str:
    return datetime.now(UTC).isoformat()


def is_valid_id(value: str) -> bool:
    """Return whether a route id is a generated UUID hex string."""
    return bool(_UUID_HEX_RE.fullmatch(value))


def _url_digest(secret: str, url: str) -> str:
    return hmac.digest(secret.encode(), url.encode(), "sha256").hex()


@dataclass
class ChatFile:
    id: str
    name: str
    path: str
    mime: str
    size: int
    text: str
    source: str  # "upload" | "fetch" | normalized MCP tool name
    kind: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "path": self.path,
            "mime": self.mime,
            "size": self.size,
            "text": self.text,
            "source": self.source,
            "kind": self.kind,
            "category": FileFormat(self.kind, self.mime).category,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChatFile:
        return cls(
            id=data["id"],
            name=data["name"],
            path=data["path"],
            mime=data.get("mime", "application/octet-stream"),
            size=data.get("size", 0),
            text=data.get("text", ""),
            source=data.get("source", "upload"),
            kind=data.get("kind", ""),
        )

    @property
    def is_image(self) -> bool:
        return self.kind == "image"

    @property
    def is_audio(self) -> bool:
        """Return whether the stored metadata identifies an audio file."""
        return self.kind == "audio"

    @property
    def is_remote(self) -> bool:
        return self.source in {"url", "fetch"}


@dataclass
class ChatMessage:
    role: str
    content: str
    attachments: list[str] = field(default_factory=list)
    token_count: dict[str, Any] | None = None
    sent_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "role": self.role,
            "content": self.content,
            "attachments": list(self.attachments),
        }
        if self.token_count is not None:
            out["token_count"] = dict(self.token_count)
        if self.sent_at is not None:
            out["sent_at"] = self.sent_at
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChatMessage:
        return cls(
            role=data.get("role", "user"),
            content=data.get("content", ""),
            attachments=list(data.get("attachments", [])),
            token_count=data.get("token_count"),
            sent_at=data.get("sent_at"),
        )


class SessionStore:
    """Manage chat sessions as JSON files under the configured data directory."""

    def __init__(self, data_dir: str | Path | None = None) -> None:
        self.data_dir = Path(data_dir or settings.data_dir).resolve()
        self.sessions_dir = self.data_dir / "sessions"
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self._remote_lock = RLock()
        self._remote_owners: dict[str, tuple[object, str]] = {}

    def find_url_file(self, session_id: str, url: str) -> ChatFile | None:
        session = self._file_session(session_id)
        if session is not None and (secret := session.get("_url_index_secret")):
            key = _url_digest(secret, url)
            for entry in session.get("files", []):
                if key in entry.get("url_keys", []):
                    return self.get_file(session_id, entry["id"])
        return None

    def reserve_url_import(self, session_id: str, owner: object, epoch: str = "") -> bool:
        with self._remote_lock:
            session = self.get(session_id)
            if session is None or session.get("_file_epoch", "") != epoch:
                raise ValueError("Session changed while importing the URL")
            if session_id in self._remote_owners:
                return False
            if "_url_index_secret" not in session:
                session["_url_index_secret"] = secrets.token_hex(32)
                self._save(session_id, session)
            self._remote_owners[session_id] = (owner, epoch)
            return True

    def release_url_import(self, session_id: str, owner: object) -> None:
        with self._remote_lock:
            reserved = self._remote_owners.get(session_id)
            if reserved is not None and reserved[0] is owner:
                del self._remote_owners[session_id]

    def save_url_file(
        self, session_id: str, owner: object, name: str, data: bytes | None,
        source: str, urls: tuple[str, ...],
    ) -> ChatFile:
        with self._remote_lock:
            session = self.get(session_id)
            if session is None or self._remote_owners.get(session_id) != (
                owner, session.get("_file_epoch", ""),
            ):
                raise ValueError("Session changed while importing the URL")
            if source not in {"url", "fetch"} or not urls:
                raise ValueError("Invalid remote file metadata")
            keys = tuple(_url_digest(session["_url_index_secret"], url) for url in urls)
            for url in urls:
                if existing := self.find_url_file(session_id, url):
                    entry = next(f for f in session["files"] if f["id"] == existing.id)
                    aliases = list(dict.fromkeys([*entry["url_keys"], *keys]))
                    if len(aliases) > _REMOTE_MAX_ALIASES:
                        raise ValueError("Remote file URL alias limit exceeded")
                    if aliases != entry["url_keys"]:
                        entry["url_keys"] = aliases
                        self.save(session)
                    return existing
            if data is None:
                raise ValueError("Saved remote file is unavailable")
            if len(data) > settings.max_fetch_mb * 1024 * 1024:
                raise ValueError("Remote file exceeds the size limit")
            records = [f for f in session["files"] if f.get("url_keys")]
            if len(records) >= _REMOTE_MAX_FILES:
                raise ValueError("Session remote file count exceeded")
            this_size = sum(max(f["size"], 1024) for f in records)
            charge = max(len(data), 1024)
            if this_size + charge > _REMOTE_SESSION_LIMIT:
                raise ValueError("Session remote file quota exceeded")
            total = this_size
            for item in self.list_sessions():
                if item["id"] != session_id:
                    other = self.get(item["id"])
                    if other is not None:
                        total += sum(
                            max(f["size"], 1024) for f in other["files"] if f.get("url_keys")
                        )
            if total + charge > _REMOTE_TOTAL_LIMIT:
                raise ValueError("Application remote file quota exceeded")
            return self.add_file(session_id, name, data, "", "", source, url_keys=keys)

    def _session_dir(self, session_id: str) -> Path:
        return self.sessions_dir / session_id

    def _session_file(self, session_id: str) -> Path:
        return self._session_dir(session_id) / "session.json"

    def _files_dir(self, session_id: str) -> Path:
        files_dir = self._session_dir(session_id) / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        return files_dir

    def list_sessions(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.sessions_dir.exists():
            return out
        for entry in sorted(
            self.sessions_dir.iterdir(),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        ):
            if not entry.is_dir():
                continue
            session_file = entry / "session.json"
            if not session_file.exists():
                continue
            try:
                data = json.loads(session_file.read_text(encoding="utf-8"))
                out.append(
                    {
                        "id": data["id"],
                        "title": data.get("title", "Untitled"),
                        "updated_at": data.get("updated_at", data.get("created_at", "")),
                    }
                )
            except Exception:  # noqa: BLE001
                continue
        return out

    def create(self, title: str | None = None) -> dict[str, Any]:
        session_id = uuid.uuid4().hex
        now = _now()
        session: dict[str, Any] = {
            "id": session_id,
            "title": title or t("session.default_title"),
            "created_at": now,
            "updated_at": now,
            "messages": [],
            "files": [],
        }
        self._session_dir(session_id).mkdir(parents=True, exist_ok=True)
        self._save(session_id, session)
        return session

    def get(self, session_id: str) -> dict[str, Any] | None:
        if not is_valid_id(session_id):
            return None
        session_file = self._session_file(session_id)
        if not session_file.exists():
            return None
        try:
            return cast(dict[str, Any], json.loads(session_file.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            return None

    def save(self, session: dict[str, Any]) -> None:
        if not is_valid_id(str(session.get("id", ""))):
            return
        session["updated_at"] = _now()
        self._save(session["id"], session)

    def _save(self, session_id: str, session: dict[str, Any]) -> None:
        if not is_valid_id(session_id):
            return
        session_file = self._session_file(session_id)
        session_file.parent.mkdir(parents=True, exist_ok=True)
        temp = session_file.with_name(f".session-{uuid.uuid4().hex}.tmp")
        try:
            temp.write_text(json.dumps(session, ensure_ascii=False, indent=2), encoding="utf-8")
            temp.replace(session_file)
        finally:
            temp.unlink(missing_ok=True)

    def delete(self, session_id: str) -> bool:
        if not is_valid_id(session_id):
            return False
        session_dir = self._session_dir(session_id)
        try:
            session_dir.resolve().relative_to(self.sessions_dir.resolve())
        except ValueError:
            return False
        if not session_dir.exists():
            return False
        try:
            shutil.rmtree(session_dir)
            return True
        except Exception:  # noqa: BLE001
            return False

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        attachments: list[str] | None = None,
        token_count: dict[str, Any] | None = None,
        *,
        sent_at: str | None = None,
    ) -> dict[str, Any] | None:
        session = self.get(session_id)
        if session is None:
            return None
        self.append_message(
            session, ChatMessage(role, content, list(attachments or []), token_count, sent_at),
        )
        self.save(session)
        return session

    def append_message(self, session: dict[str, Any], message: ChatMessage) -> dict[str, Any]:
        """Append to an in-memory session so a caller can commit related changes together."""
        msg = message.to_dict()
        session["messages"].append(msg)
        if message.role == "user" and len(session["messages"]) <= 2:
            first_user = next(
                (m for m in session["messages"] if m["role"] == "user"),
                None,
            )
            if first_user:
                title = first_user["content"].strip().replace("\n", " ")[:40]
                session["title"] = title + ("…" if len(first_user["content"]) > 40 else "")
        self._update_session_token_count(session)
        return msg

    def _update_session_token_count(self, session: dict[str, Any]) -> None:
        """Update the session token_count from the most recent assistant message.

        ``prompt_eval_count`` is the input token count for the *entire* conversation
        as seen by ollama in that response, not a per-message value.  Summing it
        across messages would over-count massively.  We therefore keep the latest
        assistant message's token_count as the authoritative session value.
        """
        messages = session.get("messages", [])
        latest_assistant_tc = None
        for m in reversed(messages):
            if m.get("role") == "assistant":
                tc = m.get("token_count")
                if tc:
                    latest_assistant_tc = tc
                    break
        if latest_assistant_tc is not None:
            session["token_count"] = dict(latest_assistant_tc)
        else:
            session.pop("token_count", None)

    def add_file(
        self,
        session_id: str,
        name: str,
        data: bytes,
        mime: str,
        text: str,
        source: str = "upload",
        *,
        url_keys: tuple[str, ...] = (),
    ) -> ChatFile:
        session = self.get(session_id)
        if session is None:
            raise ValueError("Session is unavailable")
        detected = classify_file(name, data)
        if detected.kind in {"image", "audio", "binary"}:
            text = ""
        elif source == "upload" and not text:
            if detected.kind == "pdf":
                text = extract_pdf_page(
                    data, max_chars=settings.max_attachment_text_chars,
                    max_size_mb=settings.max_upload_mb,
                ).text
            else:
                text = (decode_text(data) or "")[:settings.max_attachment_text_chars]
        file_id = uuid.uuid4().hex
        ext = Path(name).suffix
        if not re.fullmatch(r"\.[A-Za-z0-9_+.-]{1,32}", ext):
            ext = ""
        stored_name = f"{file_id}{ext}"
        file_path = self._files_dir(session_id) / stored_name
        if self._validated_file_path(session_id, file_id, str(file_path)) is None:
            raise ValueError("Invalid session storage location")
        rel_path = str(
            (self._session_dir(session_id) / "files" / stored_name).relative_to(self.data_dir)
        )
        chat_file = ChatFile(
            id=file_id,
            name=name,
            path=rel_path,
            mime=detected.mime,
            size=len(data),
            text=text,
            source=source,
            kind=detected.kind,
        )
        try:
            file_path.write_bytes(data)
            entry = chat_file.to_dict()
            if url_keys:
                entry["url_keys"] = list(dict.fromkeys(url_keys))
            session["files"].append(entry)
            self.save(session)
        except OSError:
            file_path.unlink(missing_ok=True)
            raise
        return chat_file

    def remove_file(self, session_id: str, file_id: str) -> bool:
        if not is_valid_id(session_id) or not is_valid_id(file_id):
            return False
        session = self.get(session_id)
        if session is None:
            return False
        files = session.get("files", [])
        target = next((f for f in files if f["id"] == file_id), None)
        if target is None:
            return False
        files.remove(target)
        session["files"] = files
        try:
            path = self._validated_file_path(session_id, file_id, target["path"])
            if path is not None:
                path.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        self.save(session)
        return True

    def _validated_file_path(self, session_id: str, file_id: str, stored_path: str) -> Path | None:
        if not is_valid_id(session_id) or not is_valid_id(file_id):
            return None
        directory = self._session_dir(session_id) / "files"
        requested = self.data_dir / stored_path
        path = requested.resolve()
        if path.parent != directory or path != requested or path.stem != file_id:
            return None
        return path

    def _resolve_file(
        self, session_id: str, record: dict[str, Any],
    ) -> tuple[ChatFile, Path] | None:
        chat_file = ChatFile.from_dict(record)
        try:
            path = self._validated_file_path(session_id, chat_file.id, chat_file.path)
            if path is None or not path.is_file():
                return None
            if not chat_file.kind:
                detected = classify_file(chat_file.name, path.read_bytes())
                chat_file.kind, chat_file.mime = detected.kind, detected.mime
                if detected.category != "document":
                    chat_file.text = ""
        except (OSError, ValueError):
            return None
        return chat_file, path

    def _file_session(self, session_id: str) -> dict[str, Any] | None:
        return self.get(session_id)

    def list_files(self, session_id: str) -> list[ChatFile]:
        session = self._file_session(session_id)
        if session is None:
            return []
        return [
            resolved[0] for record in session.get("files", [])
            if (resolved := self._resolve_file(session_id, record)) is not None
        ]

    def resolve_file(self, session_id: str, file_id: str) -> tuple[ChatFile, Path] | None:
        if not is_valid_id(file_id):
            return None
        session = self._file_session(session_id)
        if session is None:
            return None
        record = next((f for f in session.get("files", []) if f["id"] == file_id), None)
        return self._resolve_file(session_id, record) if record is not None else None

    def get_file(self, session_id: str, file_id: str) -> ChatFile | None:
        resolved = self.resolve_file(session_id, file_id)
        return resolved[0] if resolved else None

    def get_file_data(self, session_id: str, file_id: str) -> bytes | None:
        resolved = self.resolve_file(session_id, file_id)
        if resolved is None:
            return None
        try:
            return resolved[1].read_bytes()
        except OSError:
            return None

    def get_file_path(self, session_id: str, file_id: str) -> Path | None:
        """Return a validated path contained by the current session's files directory."""
        resolved = self.resolve_file(session_id, file_id)
        return resolved[1] if resolved else None

    def clear_messages(self, session_id: str) -> dict[str, Any] | None:
        """Clear all messages and attached files from the session."""
        if not is_valid_id(session_id):
            return None
        session = self.get(session_id)
        if session is None:
            return None
        session["messages"] = []
        session["files"] = []
        session["_file_epoch"] = uuid.uuid4().hex
        session.pop("_url_index_secret", None)
        session["updated_at"] = _now()
        session.pop("token_count", None)
        self._save(session_id, session)
        # Invalidate the metadata before removing the corresponding files.
        files_dir = self._files_dir(session_id)
        try:
            if files_dir.exists():
                shutil.rmtree(files_dir)
                files_dir.mkdir(parents=True, exist_ok=True)
        except Exception:  # noqa: BLE001
            pass
        return session
