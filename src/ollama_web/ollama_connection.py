"""Ollama endpoint and credentials shared by inference and web tools."""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

if TYPE_CHECKING:
    from starlette.requests import Request

CLOUD_HOST = "https://ollama.com"
DEFAULT_HOST = "http://127.0.0.1:11434"


@dataclass
class OllamaCredentials:
    environment: str | None = field(
        default_factory=lambda: os.getenv("OLLAMA_API_KEY", "").strip() or None, repr=False
    )
    runtime: str | None = field(default=None, repr=False)

    @property
    def key(self) -> str | None:
        return self.runtime or self.environment

    @property
    def source(self) -> str:
        if self.runtime:
            return "runtime"
        return "environment" if self.environment else "unset"


@dataclass(frozen=True)
class OllamaConnection:
    host: str = DEFAULT_HOST
    key: str | None = field(default=None, repr=False)
    web_search_provider: str = "ddgs"
    web_fetch_provider: str = "builtin"


_DEFAULT_CONNECTION = OllamaConnection()
active_connection: ContextVar[OllamaConnection] = ContextVar(
    "ollama_connection", default=_DEFAULT_CONNECTION
)


@contextmanager
def use_connection(connection: OllamaConnection) -> Iterator[None]:
    token = active_connection.set(connection)
    try:
        yield
    finally:
        active_connection.reset(token)


def is_cloud_url(url: httpx.URL) -> bool:
    return url.scheme == "https" and url.host == "ollama.com" and url.port in (None, 443)


def _parse_endpoint(value: str) -> httpx.URL:
    if any(char.isspace() or not char.isprintable() for char in value) or "\\" in value:
        raise ValueError("Invalid Ollama endpoint")
    try:
        parts = urlsplit(value)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or "?" in value
            or "#" in value
            or parts.port == 0
        ):
            raise ValueError("Invalid Ollama endpoint")
        return httpx.URL(value)
    except (ValueError, httpx.InvalidURL) as exc:
        raise ValueError("Invalid Ollama endpoint") from exc


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def normalize_endpoint(value: Any, configured_host: str | None = None) -> str:
    if not isinstance(value, str):
        raise ValueError("Ollama endpoint must be a URL")
    value = value.strip()
    if not value:
        return ""
    url = _parse_endpoint(value)
    if is_cloud_url(url) and url.path in {"/", "/api", "/api/"}:
        return CLOUD_HOST
    if url.path == "/" and _is_loopback(url.host):
        return str(url).rstrip("/")
    if configured_host:
        configured = configured_host.strip()
        if "://" not in configured:
            configured = "http://" + configured
        try:
            if str(url).rstrip("/") == str(_parse_endpoint(configured)).rstrip("/"):
                return str(url).rstrip("/")
        except ValueError:
            pass
    if configured_host is None:
        # A persisted endpoint is checked again against the current runtime when used.
        return str(url).rstrip("/")
    raise ValueError("Ollama endpoint must be local, the official cloud, or the configured host")


def connection_from_request(request: Request, app_settings: dict[str, Any]) -> OllamaConnection:
    runtime = request.app.state.settings
    try:
        host = normalize_endpoint(app_settings["ollama"]["endpoint"], runtime.ollama_host)
    except ValueError:
        host = ""
    tools = app_settings["tools"]
    if not host and runtime.ollama_host:
        try:
            host = normalize_endpoint(runtime.ollama_host)
        except ValueError:
            # The SDK also accepts shorthand host names in the startup environment.
            host = runtime.ollama_host
    return OllamaConnection(
        host or DEFAULT_HOST,
        request.app.state.ollama_credentials.key,
        tools["web_search_provider"],
        tools["web_fetch_provider"],
    )
