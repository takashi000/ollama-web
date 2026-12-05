"""Direct, DNS-pinned HTTP transport for outbound tools."""

from __future__ import annotations

import gzip
import http.client
import ipaddress
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable
from io import BytesIO
from typing import Any

import httpx

from ...config import settings

_DNS_SLOTS = threading.BoundedSemaphore(8)
_REDIRECTS = {301, 302, 303, 307, 308}


class UnsafeURL(ValueError):
    """Raised when a remote URL or its response cannot safely be used."""


class SavedURL(Exception):
    """Raised before requesting a hop whose original is already saved."""

    def __init__(self, url: str) -> None:
        super().__init__("The URL is already saved")
        self.url = url


def normalize_http_url(url: str) -> httpx.URL:
    """Canonicalize an HTTP URL without losing its encoded path or query."""
    if len(url) > 4096 or any(ord(char) < 32 or ord(char) == 127 for char in url):
        raise UnsafeURL("Invalid HTTP(S) URL.")
    authority = re.split(r"[/#?]", url.partition("://")[2], maxsplit=1)[0]
    try:
        parsed = httpx.URL(url)
    except (ValueError, httpx.InvalidURL):
        raise UnsafeURL("Invalid HTTP(S) URL.") from None
    if parsed.scheme not in {"http", "https"} or not parsed.host:
        raise UnsafeURL("Only absolute HTTP(S) URLs are allowed.")
    if parsed.userinfo or "@" in authority:
        raise UnsafeURL("URL credentials are not allowed.")
    port = 443 if parsed.scheme == "https" else 80
    if parsed.port not in (None, port):
        raise UnsafeURL("Only standard HTTP(S) ports are allowed.")
    host = parsed.host.rstrip(".").lower()
    if not host or host == "localhost" or host.endswith(".localhost") or "%" in host:
        raise UnsafeURL("Local or scoped URL hosts are not allowed.")
    return parsed.copy_with(host=host, port=None, fragment=None, raw_path=parsed.raw_path)


def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and (
        ip.ipv4_mapped is not None or ip.sixtofour is not None or ip.teredo is not None
        or ip.is_site_local or ip in ipaddress.ip_network("64:ff9b::/96")
        or ip in ipaddress.ip_network("64:ff9b:1::/48")
    ):
        return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved)


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise UnsafeURL("Remote request timed out.")
    return remaining


def _resolve(url: httpx.URL, deadline: float) -> list[tuple[Any, ...]]:
    if not _DNS_SLOTS.acquire(timeout=_remaining(deadline)):
        raise UnsafeURL("Remote DNS lookup timed out.")
    done = threading.Event()
    addresses: list[tuple[Any, ...]] = []

    def resolve() -> None:
        try:
            addresses.extend(socket.getaddrinfo(
                url.host, 443 if url.scheme == "https" else 80, type=socket.SOCK_STREAM,
            ))
        except OSError:
            pass
        finally:
            _DNS_SLOTS.release()
            done.set()

    try:
        threading.Thread(target=resolve, daemon=True).start()
    except RuntimeError:
        _DNS_SLOTS.release()
        raise UnsafeURL("Remote DNS lookup could not start.") from None
    if not done.wait(_remaining(deadline)):
        raise UnsafeURL("Remote DNS lookup timed out.")
    if not addresses or any(
        not _is_public_ip(ipaddress.ip_address(info[4][0])) for info in addresses
    ):
        raise UnsafeURL("The URL must resolve exclusively to public addresses.")
    return addresses


def validate_public_http_url(url: str) -> httpx.URL:
    """Validate a public URL before handing it to an external web provider."""
    parsed = normalize_http_url(url)
    _resolve(parsed, time.monotonic() + settings.scrape_timeout)
    return parsed


def _connect(url: httpx.URL, deadline: float) -> socket.socket:
    for family, kind, protocol, _, address in _resolve(url, deadline):
        sock = socket.socket(family, kind, protocol)
        try:
            sock.settimeout(_remaining(deadline))
            sock.connect(address)
            if url.scheme == "https":
                sock.settimeout(_remaining(deadline))
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=url.host)
            return sock
        except OSError:
            sock.close()
        except UnsafeURL:
            sock.close()
            raise
    raise UnsafeURL("Could not connect to the remote server.")


def _read_body(response: http.client.HTTPResponse, limit: int) -> bytes:
    declared = response.getheader("Content-Length")
    if declared and (not declared.isdecimal() or int(declared) > limit):
        raise UnsafeURL("Remote response exceeds the configured size limit.")
    data = response.read(limit + 1)
    if len(data) > limit or (response.length is not None and response.length != 0):
        raise UnsafeURL("Remote response is oversized or incomplete.")
    encoding = response.getheader("Content-Encoding", "identity").strip().lower()
    if encoding == "gzip":
        with gzip.GzipFile(fileobj=BytesIO(data)) as compressed:
            data = compressed.read(limit + 1)
        if len(data) > limit:
            raise UnsafeURL("Decoded response exceeds the configured size limit.")
    elif encoding not in {"", "identity"}:
        raise UnsafeURL("Unsupported remote content encoding.")
    return data


def fetch_public_bytes(
    url: str,
    *,
    max_bytes: int | None = None,
    timeout: float | None = None,
    already_saved: Callable[[str], bool] | None = None,
) -> tuple[bytes, str, str]:
    """Fetch a bounded body, revalidating and pinning every redirect hop."""
    limit = max_bytes or settings.max_fetch_mb * 1024 * 1024
    deadline = time.monotonic() + (timeout or settings.scrape_timeout)
    current = normalize_http_url(url)
    for _ in range(6):
        if already_saved is not None and already_saved(str(current)):
            raise SavedURL(str(current))
        connection = http.client.HTTPConnection(current.host)
        sock = _connect(current, deadline)
        connection.sock = sock

        def interrupt(sock: socket.socket = sock) -> None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = threading.Timer(max(0, deadline - time.monotonic()), interrupt)
        timer.daemon = True
        timer.start()
        try:
            connection.request("GET", current.raw_path.decode("ascii"), headers={
                "Host": current.netloc.decode("ascii"),
                "User-Agent": "ollama-web/0.1",
                "Accept-Encoding": "gzip, identity",
                "Connection": "close",
            })
            with connection.getresponse() as response:
                if response.status not in _REDIRECTS:
                    if not 200 <= response.status < 300 or response.status == 206:
                        raise UnsafeURL(f"Remote server returned HTTP {response.status}.")
                    data = _read_body(response, limit)
                    _remaining(deadline)
                    return data, str(current), response.getheader("Content-Type", "")
                location = response.getheader("Location")
                if not location:
                    raise UnsafeURL("Redirect without a destination.")
                following = normalize_http_url(str(current.join(location)))
                if current.scheme == "https" and following.scheme != "https":
                    raise UnsafeURL("An HTTPS URL cannot redirect to HTTP.")
                current = following
        except (OSError, EOFError, http.client.HTTPException, httpx.InvalidURL):
            raise UnsafeURL("Remote response failed or timed out.") from None
        finally:
            timer.cancel()
            connection.close()
    raise UnsafeURL("Too many redirects.")
