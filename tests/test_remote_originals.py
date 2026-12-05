"""Session and network boundaries for remote attachment originals."""

from __future__ import annotations

import asyncio
import gzip
import json
import socket
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Event

import pytest
from pypdf import PdfReader

from ollama_web import mcp
from ollama_web.config import settings
from ollama_web.routes.chat import _build_registry
from ollama_web.sessions import SessionStore
from ollama_web.tools import remote_originals, scrape
from ollama_web.tools.attachments import AttachmentAccess
from ollama_web.tools.helper import safe_http
from ollama_web.tools.helper.pagination import parse_paged_result
from ollama_web.tools.remote_originals import RemoteOriginals
from tests.support.chat_harness import running_app
from tests.support.media import png_bytes, wav_bytes
from tests.test_attachments import _chat
from tests.test_tools import _make_multipage_pdf

_URL = "https://example.com/a.txt?scope=private"
_FINAL = "https://example.com/final.txt?scope=private"


def test_only_authorized_urls_import_and_pages_reopen_locally(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    session = store.create()["id"]
    data = ("line with quotes: \"雪\"\n" * 250).encode()
    calls = []

    def download(url, **kwargs):
        calls.append(url)
        assert not kwargs["already_saved"](_FINAL)
        return data, _FINAL, "ignored"

    monkeypatch.setattr(remote_originals, "fetch_public_bytes", download)
    remote = RemoteOriginals(store, session)
    access = AttachmentAccess(store, session, remote)
    assert "user message" in access.run("read", url=_URL)
    assert not calls
    remote.allow_search_results([_URL])
    result = access.run("read", url=_URL, limit=800)
    body, more, token = parse_paged_result(result)
    first = json.loads(body)
    assert more and token and first["attachment"].startswith("attachment:")
    assert "scope" not in result
    assert "exactly one" in access.run("read", url=_URL, continue_from=token)
    assert "unavailable" in AttachmentAccess(
        store, store.create()["id"],
    ).run("read", continue_from=token)

    # Recreate the store and tool to ensure neither paging nor aliases depend on a worker.
    store = SessionStore(tmp_path)
    access = AttachmentAccess(store, session, RemoteOriginals(store, session))
    assert json.loads(access.run("read", url=_FINAL + "#fragment"))["cache_hit"] is True
    assert json.loads(access.run("read", url=_URL))["attachment"] == first["attachment"]
    parts = [first["text"]]
    while more:
        body, more, token = parse_paged_result(access.run("read", continue_from=token, limit=800))
        parts.append(json.loads(body)["text"])
    assert "".join(parts).encode() == data
    monkeypatch.setattr(settings, "secret_key", "different-auth-key-after-restart")
    assert json.loads(access.run("read", url=_FINAL))["attachment"] == first["attachment"]
    assert calls == [_URL]
    assert len(store.list_files(session)) == 1
    assert "scope" not in str(store.get(session))


def test_concurrent_url_imports_share_the_original(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    session = store.create()["id"]
    started = Event()
    finish = Event()
    calls = []

    def download(url, **_):
        calls.append(url)
        started.set()
        assert finish.wait(5)
        return b"example\n", _FINAL, ""

    monkeypatch.setattr(remote_originals, "fetch_public_bytes", download)
    with ThreadPoolExecutor(2) as executor:
        first = executor.submit(RemoteOriginals(store, session, [_URL]).acquire, _URL)
        assert started.wait(5)
        second = executor.submit(RemoteOriginals(store, session, [_URL]).acquire, _URL)
        finish.set()
        one, two = first.result(5), second.result(5)
    assert one[0].id == two[0].id
    assert [one[1], two[1]] == [False, True]
    assert calls == [_URL]


def test_unknown_redirect_alias_stops_before_saved_body(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    session = store.create()["id"]
    calls = []

    def download(url, *, already_saved, **_):
        calls.append(url)
        if already_saved(_FINAL):
            raise safe_http.SavedURL(_FINAL)
        return b"example\n", _FINAL, ""

    monkeypatch.setattr(remote_originals, "fetch_public_bytes", download)
    remote = RemoteOriginals(store, session, [_URL, _FINAL])
    initial, _ = remote.acquire(_FINAL)
    alias, cached = remote.acquire(_URL)
    assert cached and alias.id == initial.id
    assert remote.acquire(_URL)[1]
    assert calls == [_FINAL, _URL]


def test_cached_scrape_and_search_use_existing_original(tmp_path, monkeypatch):
    from ollama_web.tools import fetch

    store = SessionStore(tmp_path)
    session = store.create()["id"]
    calls = []

    def download(url, **_):
        calls.append(url)
        return b"one\ntwo\n", url, ""

    monkeypatch.setattr(remote_originals, "fetch_public_bytes", download)
    monkeypatch.setattr(scrape, "fetch_public_bytes", lambda *_a, **_kw: pytest.fail("network"))
    monkeypatch.setattr(fetch, "web_search", lambda *_a, **_kw: [{"href": _URL, "title": "text"}])
    registry = asyncio.run(_build_registry(session, store, [_URL]))
    assert "attachments" in registry.names and "pdf_to_text" not in registry.names
    first = json.loads(registry.execute("attachments", {"operation": "read", "url": _URL}))
    scraped = json.loads(registry.execute("scrape_url", {"url": _URL}))
    assert scraped["attachment"] == first["attachment"] and scraped["cache_hit"]
    fetched = registry.execute("search_and_fetch", {"query": "text", "file_type": "txt"})
    assert first["attachment"] in fetched and "one\ntwo\n" in fetched
    assert "Use attachments" in registry.execute("pdf_to_text", {"continue_from": "old"})
    assert calls == [_URL]


def test_remote_pdf_retains_raw_bytes_and_pages_in_parser_process(tmp_path, monkeypatch):
    url = "https://example.com/file.pdf"
    data = _make_multipage_pdf(["FIRST-" + "A" * 3000, "LAST-" + "B" * 10])
    expected = "\n\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(data)).pages)
    store = SessionStore(tmp_path)
    session = store.create()["id"]
    remote = RemoteOriginals(store, session, [url])
    monkeypatch.setattr(remote_originals, "fetch_public_bytes", lambda *_a, **_kw: (data, url, ""))
    access = AttachmentAccess(store, session, remote)
    result = access.run("read", url=url, limit=1400)
    parts = []
    for _ in range(10):
        body, more, token = parse_paged_result(result)
        parts.append(json.loads(body)["text"])
        if not more:
            break
        result = access.run("read", continue_from=token, limit=1400)
    assert "".join(parts) == expected
    file = store.list_files(session)[0]
    assert store.get_file_data(session, file.id) == data


def test_nested_pdf_process_and_persistent_cache_through_real_chat_worker(tmp_path):
    data = _make_multipage_pdf(["FIRST-" + "A" * 2500, "LAST-0F72"])
    url = "http://files.fixture.example/document.pdf?scope=private"
    path = "/document.pdf?scope=private"
    with running_app(tmp_path, mode="remote-attachment", remote_files={path: data}) as app:
        first = _chat(app, f"Open {url}")
        second = _chat(app, f"Open {url}")
        assert app.remote_requests == [path]
        results = [event["result"] for event in first if event["type"] == "tool_end"]
        assert len(results) > 1
        assert "LAST-0F72" in results[-1]
        cache_hits = [event["result"] for event in second if event["type"] == "tool_end"]
        assert json.loads(cache_hits[0])["cache_hit"]
        public = app.client.get(f"/api/sessions/{app.session}").json()
        assert "_url_index_secret" not in public
        assert "url_keys" not in public["files"][0]
        assert "scope=private" not in json.dumps(first)


@pytest.mark.parametrize(("name", "data", "kind"), [
    ("download", png_bytes(), "image"),
    ("sample.wav", wav_bytes(), "audio"),
    ("archive.xyz", b"\x00\x01\x02", "binary"),
])
def test_remote_media_and_binary_route_to_expected_input(tmp_path, monkeypatch, name, data, kind):
    url = "https://example.com/" + name
    store = SessionStore(tmp_path)
    session = store.create()["id"]
    monkeypatch.setattr(remote_originals, "fetch_public_bytes", lambda *_a, **_kw: (data, url, ""))
    access = AttachmentAccess(store, session, RemoteOriginals(store, session, [url]))
    result = access.run("read", url=url)
    if kind == "image":
        metadata = json.loads(result.text)
        assert len(result.artifacts) == 1
        assert result.artifacts[0].for_assistant and not result.artifacts[0].for_user
        assert result.artifacts[0].data == data
    else:
        metadata = json.loads(result)
        assert "text" not in metadata
    assert metadata["kind"] == kind
    assert access.read_bytes(metadata["attachment"]) == data


def test_remote_mcp_permission_is_independent(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create()["id"]
    upload = store.add_file(session, "a.txt", b"hello", "", "", "upload")
    remote = store.add_file(session, "a.txt", b"hello", "", "", "fetch")
    access = AttachmentAccess(store, session)
    tool = {"function": {"parameters": {"type": "object", "properties": {"data": {
        "type": "string", "contentEncoding": "base64", "contentMediaType": "text/plain",
    }}}}}
    for file in (upload, remote):
        arguments = {"data": f"attachment:{file.id}"}
        assert mcp._resolve_attachment_arguments(access, tool, arguments, allow_remote=True)[0] == {
            "data": "aGVsbG8=",
        }
    with pytest.raises(ValueError, match="URL attachments"):
        mcp._resolve_attachment_arguments(access, tool, {"data": f"attachment:{remote.id}"})


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://169.254.169.254/", "http://100.64.1.2/",
    "http://[::ffff:8.8.8.8]/", "http://[64:ff9b::7f00:1]/",
])
def test_nonpublic_targets_are_rejected(url):
    with pytest.raises(safe_http.UnsafeURL):
        safe_http.validate_public_http_url(url)


def test_dns_results_must_all_be_public(monkeypatch):
    def resolved(*_a, **_kw):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 80)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", resolved)
    with pytest.raises(safe_http.UnsafeURL, match="exclusively"):
        safe_http.fetch_public_bytes("http://example.com/file")


def test_connect_uses_numeric_dns_result_and_preserves_tls_hostname(monkeypatch):
    url = safe_http.normalize_http_url("https://example.com/file")
    address = ("8.8.8.8", 443)
    calls = []

    class Socket:
        def settimeout(self, seconds):
            assert seconds > 0

        def connect(self, target):
            calls.append(target)

    class TLS:
        def wrap_socket(self, sock, *, server_hostname):
            calls.append(server_hostname)
            return sock

    monkeypatch.setattr(
        safe_http, "_resolve",
        lambda *_: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", address)],
    )
    monkeypatch.setattr(socket, "socket", lambda *_: Socket())
    monkeypatch.setattr(safe_http.ssl, "create_default_context", TLS)
    safe_http._connect(url, safe_http.time.monotonic() + 1)
    assert calls == [address, "example.com"]


@pytest.mark.parametrize("url", [
    "https://user:pass@example.com/file", "https://@example.com/", "https://example.com:8080/",
    "file:///etc/passwd",
])
def test_rejected_origins_do_not_trigger_dns(url, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: pytest.fail("DNS called"))
    with pytest.raises(safe_http.UnsafeURL):
        safe_http.fetch_public_bytes(url)


def test_gzip_decoded_size_is_bounded():
    data = gzip.compress(b"x" * 2000)

    class Response(BytesIO):
        length = None

        def getheader(self, header, default=None):
            return {"Content-Encoding": "gzip"}.get(header, default)

    with pytest.raises(safe_http.UnsafeURL, match="Decoded"):
        safe_http._read_body(Response(data), 100)
