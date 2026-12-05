"""App launcher for the HTTP fixture. Only the fixture host is routed locally."""

import os
import socket

from ollama_web import chat_worker
from ollama_web.app import app as app
from ollama_web.tools.helper import safe_http

_original_worker = chat_worker._child
_original_connect = safe_http._connect


def _connect(url, deadline):
    if url.host == "files.fixture.example" and url.scheme == "http":
        port = int(os.environ["TEST_REMOTE_FIXTURE_PORT"])
        return socket.create_connection(("127.0.0.1", port), safe_http._remaining(deadline))
    return _original_connect(url, deadline)


def _worker(*args):
    safe_http._connect = _connect
    _original_worker(*args)


chat_worker._child = _worker
