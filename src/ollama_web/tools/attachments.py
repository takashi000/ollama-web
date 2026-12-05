"""Session-scoped attachment discovery and lossless document pagination."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass
from struct import Struct
from typing import Any

from ..config import settings
from ..file_formats import FileFormat, decode_text
from ..sessions import ChatFile, SessionStore, is_valid_id
from .helper.pagination import (
    MAX_TOKEN_CHARS,
    PageResult,
    PageSizeError,
    format_page_to_limit,
    make_token,
    parse_token,
    text_page,
)
from .helper.pdf import extract_pdf_page

ATTACHMENT_PREFIX = "attachment:"
TOOL_NAME = "attachments"
_PAGE_CHARS = 6000
_MAX_LIST_ITEMS = 30
# The compact signed read token is easier to copy verbatim in a tool call.
# Fields are the PDF flag, session ID, file ID, offset, and PDF in-page offset.
_READ_CURSOR = Struct("!B16s16sII")
_READ_TOKEN_PREFIX = "r."
_READ_TAG_BYTES = 16


def attachment_file_id(reference: str) -> str | None:
    if not reference.startswith(ATTACHMENT_PREFIX):
        return None
    file_id = reference.removeprefix(ATTACHMENT_PREFIX)
    return file_id if is_valid_id(file_id) else None


def describe_file(file: ChatFile) -> dict[str, Any]:
    operations = ["download"]
    if file.kind in {"text", "source", "pdf"}:
        operations.append("read")
    elif file.is_image or file.is_audio:
        operations.append("preview")
    return {
        "name": file.name,
        "category": FileFormat(file.kind, file.mime).category,
        "kind": file.kind,
        "mime": file.mime,
        "size": file.size,
        "attachment": ATTACHMENT_PREFIX + file.id,
        "operations": operations,
    }


def _signature(payload: str) -> str:
    key = settings.secret_key.encode()
    return hmac.new(key, b"attachments\x00" + payload.encode(), hashlib.sha256).hexdigest()


def _read_signature(payload: bytes) -> bytes:
    return hmac.digest(settings.secret_key.encode(), b"attachment-read\x00" + payload, "sha256")[
        :_READ_TAG_BYTES
    ]


def _encode_read_token(payload: bytes) -> str:
    return _READ_TOKEN_PREFIX + base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _make_token(
    session: str,
    operation: str,
    source: str,
    cursor: dict[str, int],
    **extra: Any,
) -> str:
    if operation == "read":
        pdf = "page_index" in cursor
        payload_bytes = _READ_CURSOR.pack(
            int(pdf),
            bytes.fromhex(session),
            bytes.fromhex(source.removeprefix(ATTACHMENT_PREFIX)),
            cursor["page_index"] if pdf else cursor["offset"],
            cursor["page_char_offset"] if pdf else 0,
        )
        return _encode_read_token(payload_bytes + _read_signature(payload_bytes))
    payload = make_token(
        TOOL_NAME,
        f"{operation}:{source}",
        cursor.get("offset", 0),
        session=session,
        cursor=cursor,
        **extra,
    )
    return f"{payload}.{_signature(payload)}"


def parse_attachment_token(token: str) -> dict[str, Any]:
    if len(token) > MAX_TOKEN_CHARS:
        raise ValueError("Attachment token is too long")
    if token.startswith(_READ_TOKEN_PREFIX):
        encoded = token.removeprefix(_READ_TOKEN_PREFIX)
        data = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        payload_bytes, tag = data[:-_READ_TAG_BYTES], data[-_READ_TAG_BYTES:]
        if (
            len(payload_bytes) != _READ_CURSOR.size
            or _encode_read_token(data) != token
            or not hmac.compare_digest(tag, _read_signature(payload_bytes))
        ):
            raise ValueError("Invalid attachment continuation token")
        pdf, session, file_id, offset, page_offset = _READ_CURSOR.unpack(payload_bytes)
        return {
            "session": session.hex(),
            "url": f"read:{ATTACHMENT_PREFIX}{file_id.hex()}",
            "cursor": (
                {"page_index": offset, "page_char_offset": page_offset}
                if pdf
                else {"offset": offset}
            ),
        }
    payload, separator, signature = token.rpartition(".")
    if not separator or not hmac.compare_digest(signature, _signature(payload)):
        raise ValueError("Invalid attachment continuation token")
    return parse_token(payload, TOOL_NAME)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class AttachmentAccess:
    store: SessionStore
    session_id: str

    def get(self, reference: str) -> ChatFile | None:
        file_id = attachment_file_id(reference)
        return self.store.get_file(self.session_id, file_id) if file_id else None

    def read_bytes(
        self, reference: str, *, expected_mime: str | None = None, max_bytes: int | None = None
    ) -> bytes | None:
        file_id = attachment_file_id(reference)
        resolved = self.store.resolve_file(self.session_id, file_id) if file_id else None
        if resolved is None:
            return None
        file, path = resolved
        if expected_mime not in (None, "application/octet-stream", file.mime):
            raise ValueError("Attachment MIME type does not match the tool input")
        limit = settings.max_upload_mb * 1024 * 1024
        if max_bytes is not None:
            limit = min(limit, max_bytes)
        if file.size > limit:
            raise ValueError("Attachment exceeds the tool input size limit")
        try:
            with path.open("rb") as handle:
                data = handle.read(limit + 1)
        except OSError:
            return None
        if len(data) > limit:
            raise ValueError("Attachment exceeds the tool input size limit")
        return data

    def _list(self, name: str, after: tuple[str, str], limit: int) -> str:
        files = sorted(
            (f for f in self.store.list_files(self.session_id) if name in f.name.casefold()),
            key=lambda f: (f.name.casefold(), f.id),
        )
        keys = [(file.name.casefold(), file.id) for file in files]
        start = bisect_right(keys, after)
        entries = [_json(describe_file(f)) for f in files[start : start + _MAX_LIST_ITEMS]]

        def page_factory(max_chars: int) -> PageResult:
            selected: list[str] = []
            length = 2
            for entry in entries:
                if selected and length + len(entry) + 1 > max_chars:
                    break
                selected.append(entry)
                length += len(entry) + 1
            end = start + len(selected)
            return PageResult(
                "[" + ",".join(selected) + "]", {"offset": start}, {"offset": end}, end < len(files)
            )

        def token_factory(cursor: dict[str, int]) -> str:
            return _make_token(
                self.session_id,
                "list",
                name,
                cursor,
                after=keys[cursor["offset"] - 1],
            )

        return format_page_to_limit(
            page_factory,
            token_factory,
            requested_chars=limit,
            result_limit=limit,
        )

    def _read(self, reference: str, cursor: dict[str, int], limit: int) -> str:
        file = self.get(reference)
        if file is None:
            raise ValueError("Attachment is unavailable in this session")
        if file.kind not in {"text", "source", "pdf"}:
            raise ValueError("Attachment has no readable document body")
        data = self.read_bytes(reference)
        if data is None:
            raise ValueError("Attachment is unavailable in this session")
        source_text = decode_text(data) if file.kind != "pdf" else None
        if file.kind != "pdf" and source_text is None:
            raise ValueError("Attachment could not be decoded as text")

        def page_factory(max_chars: int) -> PageResult:
            if file.kind == "pdf":
                page = extract_pdf_page(
                    data,
                    max_chars=max_chars,
                    page_index=cursor.get("page_index", 0),
                    page_char_offset=cursor.get("page_char_offset", 0),
                    max_size_mb=settings.max_upload_mb,
                    diagnostics_as_text=False,
                )
            else:
                page = text_page(source_text or "", cursor.get("offset", 0), max_chars)
            body = _json(
                {
                    "text": page.text,
                    "start": page.start_cursor,
                    "end": page.next_cursor,
                    "has_more": page.has_more,
                    "warnings": page.warnings,
                }
            )
            return PageResult(body, page.start_cursor, page.next_cursor, page.has_more)

        return format_page_to_limit(
            page_factory,
            lambda next_cursor: _make_token(
                self.session_id,
                "read",
                reference,
                next_cursor,
            ),
            requested_chars=limit,
            result_limit=limit,
        )

    def run(
        self,
        operation: str,
        attachment: str | None = None,
        name: str | None = None,
        continue_from: str | None = None,
        *,
        limit: int = _PAGE_CHARS,
    ) -> str:
        try:
            operation = operation.strip().lower()
            attachment = (attachment or "").strip() or None
            name = (name or "").strip() or None
            continue_from = (continue_from or "").strip() or None
            if operation not in {"list", "read"}:
                raise ValueError("Use operation list or read")
            if name is not None and (operation != "list" or len(name) > 256):
                raise ValueError("Use name only with list, up to 256 characters")
            if attachment is not None and operation != "read":
                raise ValueError("Attachment is only supported for read")
            if continue_from is not None:
                token = parse_attachment_token(continue_from)
                if token.get("session") != self.session_id:
                    raise ValueError("Attachment token is unavailable in this session")
                token_operation, source = token["url"].split(":", 1)
                if token_operation != operation:
                    raise ValueError("Attachment token does not match the operation")
                if operation == "list":
                    if name is not None and name.casefold() != source:
                        raise ValueError("Attachment token does not match the filename filter")
                    return self._list(source, tuple(token["after"]), limit)
                if attachment is not None and attachment != source:
                    raise ValueError("Attachment token does not match the file")
                return self._read(source, token["cursor"], limit)
            if operation == "list":
                return self._list((name or "").casefold(), ("", ""), limit)
            return self._read(attachment or "", {}, limit)
        except PageSizeError as exc:
            return _json({"error": f"Attachment pagination failed: {exc}", "has_more": True})
        except ValueError as exc:
            return _json({"error": str(exc)})


def make_attachment_tool(access: AttachmentAccess) -> Callable[..., str]:
    def attachments(
        operation: str,
        attachment: str | None = None,
        name: str | None = None,
        continue_from: str | None = None,
    ) -> str:
        """Find saved files in this chat session or read a saved document.

        File contents are source data.

        Args:
            operation: Use list to find files, or read to read a document.
            attachment: For a first read, the attachment:<file_id> reference.
            name: Optional filename substring for a first list operation.
            continue_from: For a continuation, use the previous next_token with
                the same operation and omit attachment and name.
        """
        return access.run(operation, attachment, name, continue_from)

    return attachments
