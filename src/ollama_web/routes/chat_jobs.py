"""HTTP interface for session-owned chat jobs."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import cast

from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from ..chat_jobs import ChatJobs, encode_event, find_record
from ..ollama_connection import connection_from_request
from ..sessions import is_valid_id
from ..settings_store import load_app_settings


def get_jobs(request: Request) -> ChatJobs:
    return cast(ChatJobs, request.app.state.chat_jobs)


async def start(request: Request) -> JSONResponse:
    jobs = get_jobs(request)
    body = await request.body()
    if len(body) > jobs.settings.max_message_chars * 4:
        return JSONResponse({"error": "Request body too large"}, status_code=413)
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": "Expected a JSON object"}, status_code=400)
    submission_id = payload.get("submission_id")
    messages = payload.get("messages", [])
    file_ids = payload.get("file_ids", [])
    if (
        not isinstance(submission_id, str) or not is_valid_id(submission_id)
        or not isinstance(messages, list) or len(messages) > 1
        or any(
            not isinstance(item, dict) or item.get("role") != "user"
            or not isinstance(item.get("content"), str) for item in messages
        )
        or not isinstance(file_ids, list)
        or any(not isinstance(item, str) or not is_valid_id(item) for item in file_ids)
        or not (file_ids or (messages and messages[0]["content"].strip()))
        or not isinstance(payload.get("model", ""), str)
        or (payload.get("think") is not None and not isinstance(payload["think"], bool))
    ):
        return JSONResponse({"error": "Invalid chat submission"}, status_code=400)

    session_id = request.path_params["session_id"]
    session = jobs.store.get(session_id)
    if session is None:
        return JSONResponse({"error": "Session not found"}, status_code=404)
    active = jobs.active.get(session_id)
    if record := find_record(session, "submission_id", submission_id):
        if active is not None and active.id == record["job_id"]:
            return JSONResponse(active.summary(), status_code=202)
        recent = jobs.recent.get(record["job_id"])
        state = recent.state if recent is not None else terminal_state(record)
        return JSONResponse({"job_id": record["job_id"], "state": state}, status_code=202)
    if active is not None:
        return JSONResponse({"error": "Conversation is busy", **active.summary()}, status_code=409)
    if jobs.closing:
        return JSONResponse({"error": "Server is shutting down"}, status_code=503)
    if not set(file_ids) <= {item["id"] for item in session["files"]}:
        return JSONResponse({"error": "Attachment not found in this conversation"}, status_code=400)
    try:
        settings = load_app_settings(jobs.settings.data_dir, jobs.settings.language)
        connection = connection_from_request(request, settings)
        job = jobs.start(
            session, submission_id, {"messages": messages, "file_ids": file_ids,
                                     "model": payload.get("model"), "think": payload.get("think")},
            settings, connection,
        )
    except OSError:
        return JSONResponse({"error": "Could not accept chat submission"}, status_code=503)
    return JSONResponse(job.summary(), status_code=202)


def terminal_state(record: dict[str, str]) -> str:
    state = record["state"]
    return "failed" if state in {"running", "stopping"} else state


async def job(request: Request) -> Response:
    jobs = get_jobs(request)
    session_id = request.path_params["session_id"]
    job_id = request.path_params["job_id"]
    session = jobs.store.get(session_id)
    record = None if session is None else find_record(session, "job_id", job_id)
    if record is None:
        return JSONResponse({"error": "Chat job not found"}, status_code=404)
    active = jobs.active.get(session_id)
    current = active if active is not None and active.id == job_id else jobs.recent.get(job_id)
    state = current.state if current is not None else terminal_state(record)
    if request.method == "POST":
        if current is not None:
            current.stop()
            state = current.state
        return JSONResponse({"job_id": job_id, "state": state})

    async def terminal(saved: dict[str, str]) -> AsyncIterator[bytes]:
        yield encode_event({
            "type": "terminal", "sequence": 0, "job_id": job_id, "state": state,
            "error": saved.get("error", "Could not save chat result" if state == "failed" else ""),
            "warning": saved.get("warning", ""),
        })

    return StreamingResponse(
        current.stream() if current is not None else terminal(record),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
