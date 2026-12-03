"""Requests to Ollama's hosted web search and fetch API."""

from __future__ import annotations

import json
from typing import Any

import httpx

from ..config import settings
from ..ollama_connection import CLOUD_HOST, active_connection


class OllamaWebError(ValueError):
    """A web tool failure safe to display in a chat."""


def request_web_api(operation: str, payload: dict[str, Any]) -> dict[str, Any]:
    key = active_connection.get().key
    if not key:
        raise OllamaWebError("Set an Ollama API key in General Settings to use this tool.")

    max_bytes = settings.max_fetch_mb * 1024 * 1024
    try:
        with httpx.Client(timeout=settings.scrape_timeout, follow_redirects=False) as client:
            with client.stream(
                "POST", f"{CLOUD_HOST}/api/{operation}",
                headers={"Authorization": f"Bearer {key}"},
                json=payload,
            ) as response:
                if response.status_code in {401, 403}:
                    raise OllamaWebError("Ollama web API authentication failed. Check the API key.")
                if response.status_code == 429:
                    raise OllamaWebError("Ollama web API rate limit exceeded.")
                if not response.is_success:
                    raise OllamaWebError(f"Ollama web API failed (HTTP {response.status_code}).")
                body = bytearray()
                for chunk in response.iter_bytes():
                    if len(body) + len(chunk) > max_bytes:
                        raise OllamaWebError("Ollama web API response exceeds the size limit.")
                    body.extend(chunk)
        result = json.loads(body)
    except httpx.TimeoutException:
        raise OllamaWebError("Ollama web API request timed out.") from None
    except httpx.HTTPError:
        raise OllamaWebError("Could not connect to the Ollama web API.") from None
    except (UnicodeError, json.JSONDecodeError):
        raise OllamaWebError("Ollama web API returned an invalid response.") from None
    if not isinstance(result, dict):
        raise OllamaWebError("Ollama web API returned an invalid response.")
    return result
