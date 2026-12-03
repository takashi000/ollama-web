"""Application settings API endpoints."""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse

from ..settings_store import (
    SettingsValidationError,
    load_app_settings,
    save_app_settings,
)


async def get_settings(request: Request) -> JSONResponse:
    """GET /api/settings: return effective persisted application settings."""
    runtime = request.app.state.settings
    return JSONResponse(load_app_settings(runtime.data_dir, runtime.language))


async def put_settings(request: Request) -> JSONResponse:
    """PUT /api/settings: validate and persist application settings."""
    try:
        body = await request.json()
        runtime = request.app.state.settings
        cleaned = save_app_settings(runtime.data_dir, body, configured_host=runtime.ollama_host)
    except SettingsValidationError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
    return JSONResponse(cleaned)


async def ollama_api_key(request: Request) -> JSONResponse:
    """Read the credential source or update the in-memory override."""
    credentials = request.app.state.ollama_credentials
    headers = {"Cache-Control": "no-store"}
    if request.method == "PUT":
        try:
            body = await request.json()
        except ValueError:
            body = None
        key = body.get("api_key") if isinstance(body, dict) else None
        if not isinstance(key, str) or not 0 < len(key) <= 4096 or any(
            not 33 <= ord(char) <= 126 for char in key
        ):
            return JSONResponse({"error": "Invalid API key"}, status_code=400, headers=headers)
        credentials.runtime = key
    elif request.method == "DELETE":
        credentials.runtime = None
    return JSONResponse({"source": credentials.source}, headers=headers)
