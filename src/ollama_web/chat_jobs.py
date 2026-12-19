"""Own chat workers and expose their progress independently of HTTP connections."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections import OrderedDict, deque
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

import anyio

from .chat_worker import worker_events
from .config import Settings
from .ollama_connection import OllamaConnection
from .routes.chat import _limit_text, _token_count_from_done
from .sessions import ChatMessage, SessionStore, is_valid_id

logger = logging.getLogger("ollama_web.chat_jobs")
_ACTIVE = {"running", "stopping"}


@dataclass
class ChatJob:
    id: str
    session_id: str
    state: str = "running"
    task: asyncio.Task[None] | None = None
    scope: anyio.CancelScope | None = None
    invalidated: bool = False
    content: str = ""
    thinking: str = ""
    status: str = ""
    warning: str = ""
    error: str = ""
    budget: dict[str, Any] | None = None
    done: dict[str, Any] | None = None
    tools: deque[list[dict[str, Any]]] = field(default_factory=lambda: deque(maxlen=64))
    files: list[str] = field(default_factory=list)
    sequence: int = 0
    events: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=128))
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    def summary(self) -> dict[str, str]:
        return {"job_id": self.id, "state": self.state}

    def publish(self, event: dict[str, Any]) -> None:
        self.sequence += 1
        self.events.append({**event, "sequence": self.sequence})
        self.changed.set()
        self.changed = asyncio.Event()

    def snapshot(self) -> dict[str, Any]:
        return {
            "type": "snapshot", **self.summary(), "sequence": self.sequence,
            "content": self.content, "thinking": self.thinking, "status": self.status,
            "warning": self.warning, "error": self.error, "context_budget": self.budget,
            "tools": [event for pair in self.tools for event in pair],
        }

    def accept(self, event: dict[str, Any], text_limit: int) -> None:
        kind = event["type"]
        if kind == "delta":
            if len(self.content) > text_limit:
                return
            updated = _limit_text(self.content + event["content"], text_limit)
            content = updated[len(self.content):]
            if not content:
                return
            self.content = updated
            self.status = ""
            event = {**event, "content": content}
        elif kind == "thinking":
            content = event["content"][:max(0, text_limit - len(self.thinking))]
            if not content:
                return
            self.thinking += content
            event = {**event, "content": content}
        elif kind == "tool_start":
            self.tools.append([event])
        elif kind == "tool_end":
            event = {**event, "result": (event.get("result") or "")[:2000]}
            for pair in self.tools:
                if len(pair) == 1:
                    pair.append(event)
                    break
            for media in event.get("media", []):
                file_id = str(media.get("id", ""))
                if is_valid_id(file_id) and file_id not in self.files:
                    self.files.append(file_id)
        elif kind == "context_budget":
            self.budget = event
        elif kind == "status":
            self.status = event.get("message", "")
        elif kind == "warning":
            self.warning = event.get("message", "")
        elif kind == "error":
            self.error = event.get("message") or "Chat failed"
        elif kind == "done":
            self.done = event
            return
        self.publish(event)

    def stop(self) -> None:
        if self.state != "running":
            return
        self.state = "stopping"
        self.publish({"type": "job_state", **self.summary()})
        if self.scope is not None:
            self.scope.cancel()

    async def stream(self) -> AsyncIterator[bytes]:
        snapshot = self.snapshot()
        cursor = snapshot["sequence"]
        yield encode_event(snapshot)
        if snapshot["state"] not in _ACTIVE:
            yield encode_event(self.events[-1])
            return
        while True:
            if self.events and self.events[0]["sequence"] > cursor + 1:
                snapshot = self.snapshot()
                cursor = snapshot["sequence"]
                yield encode_event(snapshot)
                if snapshot["state"] not in _ACTIVE:
                    yield encode_event(self.events[-1])
                    return
                continue
            for event in tuple(self.events):
                if event["sequence"] > cursor:
                    cursor = event["sequence"]
                    yield encode_event(event)
            if self.state not in _ACTIVE and cursor == self.sequence:
                return
            if cursor != self.sequence:
                continue
            try:
                await asyncio.wait_for(self.changed.wait(), timeout=15)
            except TimeoutError:
                yield b":\n\n"


def encode_event(event: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode()


def find_record(
    session: dict[str, Any], key: str, value: str,
) -> dict[str, Any] | None:
    for message in reversed(session["messages"]):
        record = message.get("_chat_job")
        if record is not None and record.get(key) == value:
            return cast(dict[str, Any], record)
    return None


class ChatJobs:
    """Coordinate one writer job per session on the application's event loop."""

    def __init__(self, store: SessionStore, settings: Settings) -> None:
        self.store = store
        self.settings = settings
        self.active: dict[str, ChatJob] = {}
        self.recent: OrderedDict[str, ChatJob] = OrderedDict()
        self.closing = False

    def recover(self) -> None:
        self.closing = False
        for item in self.store.list_sessions():
            session = self.store.get(item["id"])
            if session is None:
                continue
            records = [
                row["_chat_job"] for row in session["messages"]
                if row.get("_chat_job", {}).get("state") in _ACTIVE
            ]
            if records:
                for record in records:
                    record["state"] = "interrupted"
                self.store.save(session)

    def start(
        self, session: dict[str, Any], submission_id: str, payload: dict[str, Any],
        app_settings: dict[str, Any], connection: OllamaConnection,
    ) -> ChatJob:
        session_id = session["id"]
        job = ChatJob(uuid.uuid4().hex, session_id)
        snapshot = {**session, "messages": list(session["messages"])}
        raw = payload["messages"]
        content = _limit_text(raw[0]["content"], self.settings.max_message_chars) if raw else ""
        sent_at = datetime.now(UTC).astimezone().isoformat(timespec="seconds")
        row = self.store.append_message(
            session, ChatMessage("user", content, payload["file_ids"], sent_at=sent_at),
        )
        row["_chat_job"] = {**job.summary(), "submission_id": submission_id}
        # With the execution slot free, an older active record means its final save failed.
        for earlier in session["messages"][:-1]:
            previous = earlier.get("_chat_job")
            if previous and previous["state"] in _ACTIVE:
                previous.update(state="failed", error="Could not save chat result")
        self.store.save(session)
        self.active[session_id] = job
        job.task = asyncio.create_task(
            self.run(job, snapshot, payload, app_settings, connection, sent_at),
        )
        return job

    async def run(
        self, job: ChatJob, snapshot: dict[str, Any], payload: dict[str, Any],
        app_settings: dict[str, Any], connection: OllamaConnection, sent_at: str,
    ) -> None:
        try:
            with anyio.CancelScope() as scope:
                job.scope = scope
                if job.state == "running":
                    async with aclosing(worker_events(
                        self.settings, self.store, payload, job.session_id, snapshot=snapshot,
                        app_settings=app_settings, connection_settings=connection, sent_at=sent_at,
                    )) as events:
                        async for event in events:
                            if job.state == "running":
                                job.accept(event, self.settings.max_message_chars)
        except asyncio.CancelledError:
            job.state = "stopping"
            raise
        except Exception as exc:
            logger.exception("chat job failed")
            job.error = str(exc) or "Chat failed"
        finally:
            job.scope = None
            self.finish(job, snapshot.get("_file_epoch"))

    def finish(self, job: ChatJob, epoch: str | None) -> None:
        if job.state == "stopping":
            job.state = "interrupted"
        else:
            job.state = "failed" if job.error else "completed"
        try:
            session = None if job.invalidated else self.store.get(job.session_id)
            if session is not None and session.get("_file_epoch") == epoch:
                record = find_record(session, "job_id", job.id)
                if record is not None:
                    record["state"] = job.state
                    if job.state == "failed":
                        record["error"] = job.error
                    if job.warning:
                        record["warning"] = job.warning
                    content = f"[ERROR] {job.error}" if job.state == "failed" else job.content
                    if content or job.files:
                        counts = _token_count_from_done(
                            job.done, int((job.done or {}).get("num_ctx", 0)),
                        )
                        files = {item["id"] for item in session["files"]}
                        self.store.append_message(session, ChatMessage(
                            "assistant", content, [file for file in job.files if file in files],
                            counts,
                        ))
                    self.store.save(session)
        except Exception:
            logger.exception("could not save chat job %s", job.id)
            job.state = "failed"
            job.error = "Could not save chat result"
        finally:
            self.active.pop(job.session_id, None)
            event: dict[str, Any] = {
                **(job.done or {}), "type": "terminal", **job.summary(), "error": job.error,
                "warning": job.warning,
            }
            job.publish(event)
            job.task = None
            if not job.invalidated:
                self.recent[job.id] = job
                if len(self.recent) > 16:
                    self.recent.popitem(last=False)

    def invalidate(self, session_id: str) -> asyncio.Task[None] | None:
        for job_id, recent in tuple(self.recent.items()):
            if recent.session_id == session_id:
                del self.recent[job_id]
        job = self.active.get(session_id)
        if job is None:
            return None
        job.invalidated = True
        job.stop()
        return job.task

    async def shutdown(self) -> None:
        self.closing = True
        jobs = list(self.active.values())
        for job in jobs:
            job.stop()
        await asyncio.gather(*(job.task for job in jobs if job.task is not None))
