"""End-to-end URL import and pagination with the requested Ollama models."""

import json
import os

import pytest

from ollama_web.tools.helper.pagination import parse_paged_result
from tests.support.chat_harness import running_app
from tests.support.media import png_bytes
from tests.test_attachments import _chat

_URL = "http://files.fixture.example/inventory.txt"
_PATH = "/inventory.txt"
_CODE = "CIRRUS-72B9-DA61"
_MODELS = (
    "glm-5.4:cloud", "inkling-2-small:cloud", "deepseek-v4.1-flash:cloud",
    "glm-5.3-flash:cloud", "qwen3.5:2b",
)


@pytest.mark.parametrize("model", _MODELS)
@pytest.mark.skipif(os.getenv("OLLAMA_WEB_TEST_REAL_URLS") != "1", reason="opt-in Ollama calls")
def test_real_remote_file(tmp_path, model):
    host = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")
    data = (
        "".join(f"Inventory record {i:03} was verified.\n" for i in range(180))
        + f"Final verification code: {_CODE}\n"
    ).encode()
    with running_app(tmp_path, model=model, real_host=host, remote_files={_PATH: data}) as app:
        config = app.client.get("/api/settings").json()
        config["ollama"]["options"].update(num_ctx=16384, temperature=0, num_predict=2500)
        app.client.put("/api/settings", headers=app.headers, json=config).raise_for_status()
        first = _chat(
            app, f"Read the file at {_URL} and give the verification code on its last line.",
        )
        second = _chat(
            app,
            f"Try opening {_URL} again using the URL. If the file is already stored here, "
            "confirm that using the file tool.",
        )
        assert app.remote_requests == [_PATH], (first, second)
        saved = app.client.get(f"/api/sessions/{app.session}").json()["files"]
        assert len(saved) == 1 and saved[0]["name"] == "inventory.txt"
        read_pages = [
            json.loads(parse_paged_result(event["result"])[0])
            for event in first if event["type"] == "tool_end" and event["name"] == "attachments"
        ]
        assert any(isinstance(page, dict) and page.get("has_more") for page in read_pages), first
        assert any(
            event["type"] == "tool_start" and event["name"] == "attachments"
            and event["arguments"].get("continue_from") for event in first
        ), first
        assert _CODE in "".join(e["content"] for e in first if e["type"] == "delta"), first


@pytest.mark.skipif(os.getenv("OLLAMA_WEB_TEST_REAL_URLS") != "1", reason="opt-in Ollama calls")
def test_real_local_model_reopens_saved_image(tmp_path):
    host = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")
    with running_app(tmp_path, model="qwen3.5:2b", real_host=host) as app:
        upload = app.client.post(
            f"/api/sessions/{app.session}/files", headers=app.headers,
            files={"files": ("swatch.png", png_bytes(), "image/png")},
        )
        upload.raise_for_status()
        reference = "attachment:" + upload.json()["files"][0]["id"]
        config = app.client.get("/api/settings").json()
        config["ollama"]["options"].update(num_ctx=16384, temperature=0, num_predict=1200)
        app.client.put("/api/settings", headers=app.headers, json=config).raise_for_status()
        events = _chat(
            app, 'Call attachments now with {"operation":"read","attachment":'
            f'"{reference}"' + "}. Inspect the image from that call. What color is the square? "
            "Reply with one word.",
        )
        assert any(
            event["type"] == "tool_start" and event["name"] == "attachments"
            and event["arguments"].get("attachment")
            for event in events
        ), events
        answer = "".join(e["content"] for e in events if e["type"] == "delta").lower()
        assert "red" in answer, events
