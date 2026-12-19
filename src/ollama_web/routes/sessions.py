"""Session management API routes."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, cast

from starlette.datastructures import UploadFile
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response

from ..sessions import SessionStore, is_valid_id
from .chat_jobs import get_jobs

logger = logging.getLogger("ollama_web.sessions")

_UPLOAD_CHUNK_SIZE = 1024 * 1024


def _get_store(request: Request) -> SessionStore:
    return cast(SessionStore, request.app.state.session_store)


def _public_session(session: dict[str, Any]) -> dict[str, Any]:
    session.pop("_file_epoch", None)
    session.pop("_url_index_secret", None)
    for message in session["messages"]:
        job = message.pop("_chat_job", None)
        if job and job["state"] == "interrupted":
            message["chat_status"] = "interrupted"
    return session


async def _invalidate_chat(request: Request, session_id: str) -> None:
    if task := get_jobs(request).invalidate(session_id):
        await asyncio.shield(task)


async def list_sessions(request: Request) -> JSONResponse:
    store = _get_store(request)
    return JSONResponse({"sessions": store.list_sessions()})


async def create_session(request: Request) -> JSONResponse:
    store = _get_store(request)
    raw = await request.body()
    body = json.loads(raw.decode("utf-8")) if raw else {}
    title = body.get("title")
    session = store.create(title=title)
    return JSONResponse(session)


async def get_session(request: Request) -> JSONResponse:
    store = _get_store(request)
    session_id = request.path_params["session_id"]
    if not is_valid_id(session_id):
        return JSONResponse({"error": "Invalid session id"}, status_code=400)
    session = store.get(session_id)
    if session is None:
        return JSONResponse({"error": "Session not found"}, status_code=404)
    session["files"] = [file.to_dict() for file in store.list_files(session_id)]
    active = get_jobs(request).active.get(session_id)
    session["active_chat_job"] = active.summary() if active and not active.invalidated else None
    return JSONResponse(_public_session(session))


async def delete_session(request: Request) -> JSONResponse:
    store = _get_store(request)
    session_id = request.path_params["session_id"]
    if not is_valid_id(session_id):
        return JSONResponse({"error": "Invalid session id"}, status_code=400)
    ok = store.delete(session_id)
    if not ok:
        return JSONResponse({"error": "Session not found"}, status_code=404)
    await _invalidate_chat(request, session_id)
    return JSONResponse({"deleted": True})


async def upload_file(request: Request) -> JSONResponse:
    store = _get_store(request)
    session_id = request.path_params["session_id"]
    if not is_valid_id(session_id):
        return JSONResponse({"error": "Invalid session id"}, status_code=400)
    session = store.get(session_id)
    if session is None:
        return JSONResponse({"error": "Session not found"}, status_code=404)

    max_size = request.app.state.settings.max_upload_mb * 1024 * 1024
    try:
        form = await request.form()
    except Exception as exc:  # noqa: BLE001
        logger.error("failed to parse multipart form: %s", exc)
        return JSONResponse({"error": f"Invalid form data: {exc}"}, status_code=400)

    files = form.getlist("files") if hasattr(form, "getlist") else [form.get("files")]
    results: list[dict[str, Any]] = []
    for upload in files:
        if upload is None:
            continue
        if not hasattr(upload, "read"):
            results.append({"name": "unknown", "error": "Invalid upload"})
            continue
        upload_file = cast(UploadFile, upload)
        try:
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = await upload_file.read(_UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_size:
                    raise ValueError(
                        f"File exceeds {request.app.state.settings.max_upload_mb} MB limit"
                    )
                chunks.append(chunk)
            data = b"".join(chunks)
        except Exception as exc:  # noqa: BLE001
            results.append({"name": getattr(upload_file, "filename", "unknown"), "error": str(exc)})
            continue
        if len(data) > max_size:
            results.append(
                {
                    "name": getattr(upload_file, "filename", "unknown"),
                    "error": f"File exceeds {request.app.state.settings.max_upload_mb} MB limit",
                }
            )
            continue

        name = getattr(upload_file, "filename", "uploaded-file") or "uploaded-file"
        content_type = getattr(upload_file, "content_type", None) or "application/octet-stream"
        try:
            chat_file = store.add_file(session_id, name, data, content_type, "")
        except (OSError, ValueError):
            logger.exception("failed to store uploaded file")
            results.append({"name": name, "error": "Could not store file"})
        else:
            results.append(chat_file.to_dict())

    await form.close()
    return JSONResponse({"files": results})


async def delete_file(request: Request) -> JSONResponse:
    store = _get_store(request)
    session_id = request.path_params["session_id"]
    file_id = request.path_params["file_id"]
    if not is_valid_id(session_id) or not is_valid_id(file_id):
        return JSONResponse({"error": "Invalid id"}, status_code=400)
    ok = store.remove_file(session_id, file_id)
    if not ok:
        return JSONResponse({"error": "File not found"}, status_code=404)
    return JSONResponse({"deleted": True})


async def get_file_content(request: Request) -> Response:
    """Serve a stored image or audio file from the authenticated origin."""
    store = _get_store(request)
    session_id = request.path_params["session_id"]
    file_id = request.path_params["file_id"]
    if not is_valid_id(session_id) or not is_valid_id(file_id):
        return JSONResponse({"error": "Invalid id"}, status_code=400)
    resolved = store.resolve_file(session_id, file_id)
    if resolved is None:
        return JSONResponse({"error": "File not found"}, status_code=404)

    chat_file, path = resolved
    if not (chat_file.is_image or chat_file.is_audio):
        return JSONResponse({"error": "File is not previewable"}, status_code=415)

    return FileResponse(
        path,
        media_type=chat_file.mime,
        filename=chat_file.name,
        content_disposition_type="inline",
        headers={"Cache-Control": "private, no-store"},
    )


async def clear_messages(request: Request) -> JSONResponse:
    store = _get_store(request)
    session_id = request.path_params["session_id"]
    if not is_valid_id(session_id):
        return JSONResponse({"error": "Invalid session id"}, status_code=400)
    session = store.clear_messages(session_id)
    if session is None:
        return JSONResponse({"error": "Session not found"}, status_code=404)
    await _invalidate_chat(request, session_id)
    return JSONResponse({"cleared": True, "session": _public_session(session)})
