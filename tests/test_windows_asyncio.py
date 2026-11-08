"""Regression checks for shutdown errors interrupting Proactor cleanup."""

from __future__ import annotations

import asyncio
import inspect
import logging
import select
import socket
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ollama_web import windows_asyncio as compat

if sys.platform == "win32":
    from asyncio import proactor_events

    # Capture before other tests start an ASGI lifespan and install the guard.
    _RUNTIME_METHOD = proactor_events._ProactorBasePipeTransport._call_connection_lost


def make_transport(*, shutdown_error=None, protocol_error=None, server=True, fd=123):
    sock = Mock()
    sock.fileno.return_value = fd
    sock.shutdown.side_effect = shutdown_error
    protocol = Mock()
    protocol.connection_lost.side_effect = protocol_error
    owner = Mock() if server else None
    transport = SimpleNamespace(
        _called_connection_lost=False, _sock=sock, _protocol=protocol, _server=owner
    )
    return transport, sock, protocol, owner


def assert_cleaned(transport, sock, protocol, owner, incoming):
    sock.close.assert_called_once_with()
    protocol.connection_lost.assert_called_once_with(incoming)
    if owner is not None:
        owner._detach.assert_called_once_with(transport)
    assert transport._sock is None
    assert transport._server is None
    assert transport._called_connection_lost is True


@pytest.mark.parametrize(
    "error",
    [None, ConnectionResetError(10054, "reset"), BrokenPipeError(), ConnectionAbortedError()],
)
@pytest.mark.parametrize("server", [False, True])
def test_shutdown_connection_errors_complete_cleanup(error, server):
    transport, sock, protocol, owner = make_transport(shutdown_error=error, server=server)
    incoming = ConnectionResetError("read already failed")
    compat._call_connection_lost(transport, incoming)
    assert_cleaned(transport, sock, protocol, owner, incoming)
    sock.shutdown.assert_called_once_with(socket.SHUT_RDWR)
    # Repeated scheduled callbacks must not close or notify a second time.
    compat._call_connection_lost(transport, incoming)
    assert_cleaned(transport, sock, protocol, owner, incoming)


@pytest.mark.parametrize("protocol_error", [ValueError("callback failed"), ConnectionResetError()])
def test_protocol_exceptions_propagate_after_cleanup(protocol_error):
    transport, sock, protocol, owner = make_transport(
        shutdown_error=ConnectionResetError(), protocol_error=protocol_error
    )
    with pytest.raises(type(protocol_error)) as raised:
        compat._call_connection_lost(transport, None)
    assert raised.value is protocol_error
    assert_cleaned(transport, sock, protocol, owner, None)


@pytest.mark.parametrize("where", ["shutdown", "close", "detach"])
def test_unrelated_cleanup_errors_are_not_suppressed(where):
    transport, sock, _protocol, owner = make_transport()
    failure = OSError("unrelated failure")
    target = owner._detach if where == "detach" else getattr(sock, where)
    target.side_effect = failure
    with pytest.raises(OSError) as raised:
        compat._call_connection_lost(transport, None)
    assert raised.value is failure
    assert transport._called_connection_lost is False


@pytest.mark.parametrize("pipe", [False, True])
def test_closed_socket_and_pipe_skip_shutdown(pipe):
    transport, sock, protocol, owner = make_transport(fd=-1)
    if pipe:
        del sock.shutdown
    compat._call_connection_lost(transport, None)
    assert_cleaned(transport, sock, protocol, owner, None)
    if not pipe:
        sock.shutdown.assert_not_called()


@pytest.fixture
def runtime(monkeypatch):
    """Simulate applicability without importing Windows APIs on other platforms."""
    class Proactor:
        pass

    method = Mock()
    method.__module__ = "asyncio.proactor_events"
    method.__qualname__ = "_ProactorBasePipeTransport._call_connection_lost"
    transport = SimpleNamespace(_call_connection_lost=method)
    module = SimpleNamespace(
        __name__="asyncio.proactor_events",
        BaseProactorEventLoop=Proactor,
        _ProactorBasePipeTransport=transport,
    )
    fake_sys = SimpleNamespace(
        platform="win32", implementation=SimpleNamespace(name="cpython"), version_info=(3, 14, 3)
    )
    importer = Mock(return_value=module)
    # Obtain the runtime source only in the real-Windows integration tests.
    monkeypatch.setattr(compat, "sys", fake_sys)
    monkeypatch.setattr(compat, "importlib", SimpleNamespace(import_module=importer))
    monkeypatch.setattr(compat.asyncio, "get_running_loop", lambda: Proactor())
    source_reader = Mock(return_value="def unknown(): pass")
    monkeypatch.setattr(compat, "inspect", SimpleNamespace(getsource=source_reader))
    return fake_sys, module, method, source_reader, importer


@pytest.mark.parametrize("change", ["linux", "pypy", "3.15", "selector"])
def test_inapplicable_runtime_is_untouched(runtime, monkeypatch, change):
    fake_sys, module, original, _reader, importer = runtime
    if change == "linux":
        fake_sys.platform = "linux"
    elif change == "pypy":
        fake_sys.implementation.name = "pypy"
    elif change == "3.15":
        fake_sys.version_info = (3, 15, 0)
    else:
        monkeypatch.setattr(compat.asyncio, "get_running_loop", object)
    assert compat.install_proactor_cleanup_guard() == "not-applicable"
    assert module._ProactorBasePipeTransport._call_connection_lost is original
    if change != "selector":
        importer.assert_not_called()


def test_installs_once_on_recognized_unfixed_method(runtime, monkeypatch, caplog):
    _sys, module, _original, _reader, _importer = runtime
    # Applicability mechanics are separate from the real-source fingerprint
    # check below; use this fixture's AST hash as the accepted baseline here.
    fingerprint = compat.hashlib.sha256(
        compat.ast.dump(compat.ast.parse("def unknown(): pass")).encode()
    ).hexdigest()
    monkeypatch.setattr(compat, "_UNFIXED", fingerprint)
    with caplog.at_level(logging.INFO, logger=compat.__name__):
        assert compat.install_proactor_cleanup_guard() == "installed"
        assert compat.install_proactor_cleanup_guard() == "already-installed"
    assert module._ProactorBasePipeTransport._call_connection_lost is compat._call_connection_lost
    assert caplog.text.count("Installed Windows") == 1


def test_upstream_fixed_runtime_is_not_patched(runtime, monkeypatch):
    _sys, module, original, _reader, _importer = runtime
    fingerprint = compat.hashlib.sha256(
        compat.ast.dump(compat.ast.parse("def unknown(): pass")).encode()
    ).hexdigest()
    monkeypatch.setattr(compat, "_FIXED", fingerprint)
    assert compat.install_proactor_cleanup_guard() == "upstream-fixed"
    assert module._ProactorBasePipeTransport._call_connection_lost is original


@pytest.mark.parametrize("unreadable", [False, True])
def test_unknown_source_is_untouched_and_reported(runtime, caplog, unreadable):
    _sys, module, original, reader, _importer = runtime
    if unreadable:
        reader.side_effect = OSError("no source available")
    assert compat.install_proactor_cleanup_guard() == "unknown-implementation"
    assert module._ProactorBasePipeTransport._call_connection_lost is original
    assert "unrecognized runtime" in caplog.text


@pytest.mark.skipif(sys.platform != "win32", reason="requires real Windows Proactor sockets")
def test_real_fin_then_reset_completes_cleanup(monkeypatch):
    """Control FIN/RST ordering; do not depend on a browser's timing choices."""
    from asyncio import proactor_events

    cls = proactor_events._ProactorBasePipeTransport
    original = cls._call_connection_lost
    # monkeypatch restores the process-global method even when assertions fail.
    monkeypatch.setattr(cls, "_call_connection_lost", original)
    errors = []
    completed = []

    async def scenario():
        loop = asyncio.get_running_loop()
        result = compat.install_proactor_cleanup_guard()
        assert result in {"installed", "already-installed", "upstream-fixed"}
        fixed = cls._call_connection_lost

        def observed(transport, exc):
            try:
                fixed(transport, exc)
            finally:
                completed.append(transport)

        monkeypatch.setattr(cls, "_call_connection_lost", observed)
        loop.set_exception_handler(lambda _loop, context: errors.append(context))

        async def roundtrip():
            fin_seen = threading.Event()
            peer_closed = threading.Event()
            lost = loop.create_future()
            client_errors = []

            class Protocol(asyncio.Protocol):
                def connection_made(self, transport):
                    self.transport = transport

                def data_received(self, data):
                    self.transport.write(b"X" * 4096)

                def eof_received(self):
                    # Test-only synchronization: consume FIN, then let the peer
                    # close unread data before scheduling normal EOF cleanup.
                    fin_seen.set()
                    assert peer_closed.wait(3)

                def connection_lost(self, exc):
                    assert not lost.done(), "duplicate protocol notification"
                    lost.set_result(None)

            server = await loop.create_server(Protocol, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]

            def client():
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=3) as peer:
                        peer.sendall(b"request")
                        assert select.select([peer], [], [], 3)[0]
                        peer.shutdown(socket.SHUT_WR)
                        assert fin_seen.wait(3)
                        # Unread response + FIN then close produces RST.
                    peer_closed.set()
                except BaseException as error:
                    client_errors.append(error)
                    peer_closed.set()

            thread = threading.Thread(target=client, daemon=True)
            thread.start()
            try:
                await asyncio.wait_for(lost, 5)
                await asyncio.sleep(0)  # allow the cleanup's finally block to finish
            finally:
                server.close()
                await asyncio.wait_for(server.wait_closed(), 5)
                await asyncio.to_thread(thread.join, 5)
            assert not thread.is_alive()
            assert not client_errors

        for _ in range(10):
            await roundtrip()
        assert len(completed) == 10
        assert not errors
        for transport in completed:
            assert transport._sock is None
            assert transport._server is None
            assert transport._called_connection_lost

    asyncio.run(scenario(), loop_factory=asyncio.ProactorEventLoop)


@pytest.mark.skipif(sys.platform != "win32", reason="checks actual CPython Windows source")
def test_known_fingerprints_match_runtime_and_official_guard():
    source = compat.textwrap.dedent(inspect.getsource(_RUNTIME_METHOD))
    digest = compat.hashlib.sha256(compat.ast.dump(compat.ast.parse(source)).encode()).hexdigest()
    assert digest in {compat._UNFIXED, compat._FIXED}
    if digest == compat._UNFIXED:
        fixed = source.replace(
            "            self._sock.shutdown(socket.SHUT_RDWR)",
            "            try:\n"
            "                self._sock.shutdown(socket.SHUT_RDWR)\n"
            "            except ConnectionError:\n"
            "                pass",
        )
        assert compat.hashlib.sha256(
            compat.ast.dump(compat.ast.parse(fixed)).encode()
        ).hexdigest() == compat._FIXED
