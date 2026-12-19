"""Inject a non-cooperative parser into the real request worker for lifecycle tests."""

import os
import time
from pathlib import Path


def blocked_pdf_worker(
    connection, stop, runtime, payload, session_id, snapshot, app_settings, connection_settings,
    sent_at,
):
    from ollama_web.chat_worker import _child
    from ollama_web.tools.helper import pdf

    def parse_forever(*args, **kwargs):
        marker = Path(payload["marker"])
        marker.with_suffix(".tmp").write_text(str(os.getpid()))
        marker.with_suffix(".tmp").replace(marker)
        while True:
            sum(range(10000))

    pdf.PdfReader = parse_forever
    _child(
        connection, stop, runtime, payload, session_id, snapshot, app_settings, connection_settings,
        sent_at,
    )


def crashing_worker(
    connection, stop, runtime, payload, session_id, snapshot, app_settings, connection_settings,
    sent_at,
):
    if os.name != "nt":
        os.setsid()
    connection.recv()
    os._exit(23)


def late_artifact_worker(
    connection, stop, runtime, payload, session_id, snapshot, app_settings, connection_settings,
    sent_at,
):
    if os.name != "nt":
        os.setsid()
    connection.recv()
    connection.send(("event", {"type": "status"}))
    release = Path(payload["release"])
    while not release.exists() and not stop.is_set():
        time.sleep(0.01)
    if stop.is_set():
        return
    connection.send(("file", (session_id, "late.txt", b"late", "text/plain", "", "fixture")))
    connection.recv()
    connection.send(("finished", None))
