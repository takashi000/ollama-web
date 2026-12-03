"""API routes for model listing and health checks."""

from __future__ import annotations

from functools import partial

import anyio
from starlette.requests import Request
from starlette.responses import JSONResponse

from ollama_web import llm

from ..ollama_connection import connection_from_request, use_connection
from ..settings_store import load_app_settings


async def _model_list(request: Request) -> list[str]:
    runtime = request.app.state.settings
    connection = connection_from_request(
        request, load_app_settings(runtime.data_dir, runtime.language)
    )
    with use_connection(connection):
        return await anyio.to_thread.run_sync(
            partial(llm.list_models, host=connection.host, strict=True)
        )


async def get_models(request: Request) -> JSONResponse:
    """Return available Ollama models as JSON."""
    try:
        models = await _model_list(request)
    except Exception:  # noqa: BLE001
        return JSONResponse({"models": [], "error": "Ollama connection failed"}, status_code=502)
    return JSONResponse({"models": models})


async def get_model_capabilities(request: Request) -> JSONResponse:
    """Return capabilities for a single model via ``ollama.show()``.

    The response contains the raw capability strings reported by ollama, e.g.
    ``{"capabilities": ["vision", "tools", "thinking"]}``. Unknown models or
    connection failures return an empty list.
    """
    model = request.path_params["model"]
    runtime = request.app.state.settings
    connection = connection_from_request(
        request, load_app_settings(runtime.data_dir, runtime.language)
    )
    with use_connection(connection):
        caps = sorted(await anyio.to_thread.run_sync(
            partial(llm.get_model_capabilities, model, host=connection.host)
        ))
    return JSONResponse({"capabilities": caps})


async def health(request: Request) -> JSONResponse:
    """Report Ollama server reachability."""
    try:
        models = await _model_list(request)
    except Exception:  # noqa: BLE001
        return JSONResponse({"reachable": False, "models": []})
    return JSONResponse({"reachable": True, "models": models})
