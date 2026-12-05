"""Run remote PDF extraction with memory and wall-clock limits."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import time
from dataclasses import asdict
from typing import Any

from ...config import settings
from ...context_budget import ResultBudget, current_result_budget
from .pagination import PageSizeError

_MEMORY_BYTES = 384 * 1024 * 1024
_TIMEOUT_SECONDS = 8
_WINDOWS_ENV = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE"}


def pdf_deadline() -> float:
    return time.monotonic() + _TIMEOUT_SECONDS


def run_pdf_worker(
    data: bytes, request: dict[str, Any], *, deadline: float | None = None,
) -> str:
    timeout = _TIMEOUT_SECONDS if deadline is None else deadline - time.monotonic()
    if timeout <= 0:
        raise ValueError("Remote PDF extraction exceeded its time limit")
    env = {key: value for key, value in os.environ.items() if key.upper() in _WINDOWS_ENV}
    budget = current_result_budget.get()
    request = {
        **request,
        "max_pdf_pages": settings.max_pdf_pages,
        "max_fetch_mb": settings.max_fetch_mb,
        "max_upload_mb": settings.max_upload_mb,
        "budget": asdict(budget) if budget is not None else None,
    }
    input_bytes = json.dumps(request, ensure_ascii=True).encode("ascii") + b"\n" + data
    try:
        parser = subprocess.Popen(
            [sys.executable, "-I", "-m", "ollama_web.tools.helper.pdf_worker"],
            env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except OSError:
        raise ValueError("Remote PDF parser could not start") from None
    with parser as process:
        job = None
        try:
            if os.name == "nt":
                from ...chat_worker import _WindowsJob

                job = _WindowsJob(process.pid, memory_bytes=_MEMORY_BYTES)
            output, _ = process.communicate(input_bytes, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
            process.communicate()
            raise ValueError("Remote PDF extraction exceeded its limits or could not run") from None
        finally:
            if job is not None:
                job.close()
        if process.returncode != 0:
            raise ValueError("Remote PDF could not be extracted")
    result = json.loads(output)
    if result.get("page_size_error"):
        raise PageSizeError("Paged result metadata exceeds the configured result limit.")
    return str(result["text"])


def _main() -> None:
    if os.name != "nt":
        resource = importlib.import_module("resource")

        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        limit = _MEMORY_BYTES if hard == resource.RLIM_INFINITY else min(hard, _MEMORY_BYTES)
        resource.setrlimit(resource.RLIMIT_AS, (limit, hard))
    request = json.loads(sys.stdin.buffer.readline())
    settings.max_pdf_pages = request["max_pdf_pages"]
    settings.max_fetch_mb = request["max_fetch_mb"]
    settings.max_upload_mb = request["max_upload_mb"]
    if request["budget"] is not None:
        current_result_budget.set(ResultBudget(**request["budget"]))
    data = sys.stdin.buffer.read()
    try:
        if request["action"] == "attachment":
            from ..attachments import render_document

            result = render_document(
                data, "pdf", "", "", request["cursor"], request["limit"],
                request["info"], unsigned=True,
            )
        elif request["action"] == "search_page":
            from .pdf import extract_pdf_page

            result = json.dumps(asdict(extract_pdf_page(data, **request["cursor"])))
        else:
            raise ValueError("Unknown PDF operation")
        print(json.dumps({"text": result}, ensure_ascii=True))
    except PageSizeError:
        print('{"page_size_error":true}')


if __name__ == "__main__":
    _main()
