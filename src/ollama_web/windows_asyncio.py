"""Temporary CPython 3.14 Proactor cleanup compatibility (gh-160429).

The cleanup below is adapted from CPython, Copyright (c) 2001 Python Software
Foundation; All Rights Reserved. See PYTHON-LICENSE.txt. The only behavioral
change is the upstream ConnectionError guard immediately around shutdown().
Remove this module once supported Windows runtimes all contain the upstream fix.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib
import inspect
import logging
import socket
import sys
import textwrap
from typing import Any

logger = logging.getLogger(__name__)

# SHA-256 of ast.dump(ast.parse(dedent(inspect.getsource(method)))).
# Ignore comments/formatting, but accept no unreviewed executable changes.
_UNFIXED = "424523ff3293e02e79b7a0e1c6aa7ae9b3568ce22c9aaed0597500d24f591109"
_FIXED = "dcfce78d4c801107a3291d670ff78d3ee4b4da0864029e607dbf0e1ab8273053"


def _call_connection_lost(self: Any, exc: BaseException | None) -> None:
    if self._called_connection_lost:
        return
    try:
        self._protocol.connection_lost(exc)
    finally:
        if hasattr(self._sock, "shutdown") and self._sock.fileno() != -1:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except ConnectionError:
                pass
        self._sock.close()
        self._sock = None
        server = self._server
        if server is not None:
            server._detach(self)
            self._server = None
        self._called_connection_lost = True


def install_proactor_cleanup_guard() -> str:
    """Install only on a running Windows Proactor with a known unfixed method.

    Called during ASGI startup, before HTTP connections are accepted. The patch
    remains process-wide: restoring it on app shutdown could break pending
    transport cleanup or another app in the same process. No exception handler
    or loop policy is changed. Unknown implementations are left untouched.
    """
    if (
        sys.platform != "win32"
        or sys.implementation.name != "cpython"
        or sys.version_info[:2] != (3, 14)
    ):
        return "not-applicable"
    module = importlib.import_module("asyncio.proactor_events")
    if not isinstance(asyncio.get_running_loop(), module.BaseProactorEventLoop):
        return "not-applicable"
    transport = module._ProactorBasePipeTransport
    current = transport._call_connection_lost
    if current is _call_connection_lost:
        return "already-installed"
    try:
        source = textwrap.dedent(inspect.getsource(current))
        fingerprint = hashlib.sha256(ast.dump(ast.parse(source)).encode()).hexdigest()
    except (OSError, TypeError, SyntaxError):
        fingerprint = None
    if fingerprint == _FIXED:
        logger.info("Windows Proactor cleanup is already fixed upstream; guard not needed")
        return "upstream-fixed"
    if (
        fingerprint != _UNFIXED
        or current.__module__ != module.__name__
        or current.__qualname__ != "_ProactorBasePipeTransport._call_connection_lost"
    ):
        logger.warning(
            "Windows Proactor cleanup guard not applied: unrecognized runtime implementation"
        )
        return "unknown-implementation"
    transport._call_connection_lost = _call_connection_lost
    logger.info("Installed Windows Proactor shutdown cleanup guard (CPython gh-160429)")
    return "installed"
