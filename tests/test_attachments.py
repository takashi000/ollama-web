"""Attachment classification, session boundaries and opt-in real Ollama checks."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from types import SimpleNamespace

import pytest
from ollama import Message
from ollama._utils import convert_function_to_tool

from ollama_web import llm, mcp
from ollama_web.chat_worker import _WorkerStore
from ollama_web.config import settings
from ollama_web.file_formats import (
    SOURCE_EXTENSIONS,
    SOURCE_NAMES,
    TEXT_EXTENSIONS,
    TEXT_NAMES,
    FileFormat,
    classify_file,
)
from ollama_web.sessions import SessionStore
from ollama_web.tools.attachments import AttachmentAccess, make_attachment_tool
from ollama_web.tools.helper.pagination import parse_paged_result
from ollama_web.tools.registry import ToolExecutionResult, ToolRegistry
from tests.support.chat_harness import running_app
from tests.support.media import png_bytes, wav_bytes


@pytest.mark.parametrize("extension", sorted(SOURCE_EXTENSIONS))
def test_source_extensions(extension):
    assert classify_file(f"sample.{extension.upper()}", b"# test source\n").kind == "source"


@pytest.mark.parametrize("name", sorted(SOURCE_NAMES))
def test_source_filenames(name):
    assert classify_file(name, b"# test source\n").kind == "source"


@pytest.mark.parametrize(
    "name",
    sorted(TEXT_NAMES | {"sample." + extension for extension in TEXT_EXTENSIONS}),
)
def test_text_formats(name):
    assert classify_file(name, "日本語\n".encode("cp932")).kind == "text"


def test_content_wins_over_file_extension():
    packet = b"\x47\x40\x01\x10" + b"A" * 184
    assert classify_file("camera.ts", packet * 4).kind == "binary"
    assert classify_file("camera.mts", (b"1234" + packet) * 4).kind == "binary"
    assert classify_file("README", b"Readable text").kind == "text"
    assert classify_file("unknown.zzz", b"Readable text").kind == "text"
    assert classify_file("unknown.zzz", b"\x00\xff").kind == "binary"
    assert classify_file("forged.png", b"<script>untrusted</script>").kind == "text"
    assert classify_file("picture.txt", png_bytes()) == FileFormat("image", "image/png")
    assert classify_file("sound", wav_bytes()) == FileFormat("audio", "audio/wav")


def test_listing_and_lossless_text_pagination(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create()["id"]
    other = store.create()["id"]
    access = AttachmentAccess(store, session)
    schema = convert_function_to_tool(make_attachment_tool(access)).model_dump(exclude_none=True)
    assert schema["function"]["parameters"]["required"] == ["operation"]
    content = "売上明細\r\n" * 1800 + "最終行\n"
    file = store.add_file(session, "明細.CSV", content.encode("cp932"), "text/csv", "")
    store.add_message(session, "user", "Earlier attachment", attachments=[file.id])
    for _ in range(33):
        store.add_file(session, "Duplicate.txt", b"sample", "text/plain", "")
    store.add_file(other, "Duplicate.txt", b"private", "text/plain", "")

    page = access.run("list", name="DUPLICATE")
    ids = []
    while True:
        body, more, token = parse_paged_result(page)
        ids.extend(item["attachment"] for item in json.loads(body))
        if not more:
            break
        page = access.run("list", continue_from=token)
    assert len(ids) == len(set(ids)) == 33

    reference = f"attachment:{file.id}"
    page = access.run("read", reference, limit=800)
    _, _, first_token = parse_paged_result(page)
    assert first_token and len(first_token) < 100
    other_access = AttachmentAccess(store, other)
    assert "unavailable" in other_access.run("read", continue_from=first_token)
    assert "Invalid" in access.run("read", continue_from=first_token + "0")
    parts = []
    while True:
        body, more, token = parse_paged_result(page)
        parts.append(json.loads(body)["text"])
        if not more:
            break
        page = access.run("read", continue_from=token, limit=800)
    assert "".join(parts) == content
    assert store.remove_file(session, file.id)
    assert "unavailable" in access.run("read", continue_from=first_token)


def test_legacy_record_and_path_validation(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create()
    file = store.add_file(session["id"], "legacy.txt", b"legacy", "text/plain", "")
    record = store.get(session["id"])
    assert record is not None
    del record["files"][0]["kind"]
    store.save(record)
    assert store.list_files(session["id"])[0].kind == "text"
    other = store.create()["id"]
    other_file = store.add_file(other, "private.txt", b"private", "text/plain", "")
    record["files"][0]["path"] = other_file.path
    store.save(record)
    assert store.resolve_file(session["id"], file.id) is None


def test_worker_file_lookup_uses_live_session(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create()["id"]
    file = store.add_file(session, "notes.txt", b"notes", "text/plain", "")
    other = store.create()["id"]
    private = store.add_file(other, "private.txt", b"private", "text/plain", "")
    worker = _WorkerStore(str(tmp_path), None, store.get(session))
    assert worker.get_file_data(session, file.id) == b"notes"
    assert worker.get_file_data(other, private.id) is None
    assert store.remove_file(session, file.id)
    assert worker.get_file_data(session, file.id) is None
    assert worker.list_files(session) == []


def test_llm_receives_document_text_without_rewriting(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    session = store.create()["id"]
    content = "Header\nExample bearer: Bearer sample-value\ntoken: example-only\n"
    file = store.add_file(session, "report.txt", content.encode(), "text/plain", "")
    registry = ToolRegistry()
    registry.register(make_attachment_tool(AttachmentAccess(store, session)))
    received = []

    def chat(**kwargs):
        if received:
            received.append(kwargs["messages"][-1].content)
            return [SimpleNamespace(message=Message(role="assistant", content="ok"))]
        received.append(kwargs["messages"][-1].content)
        call = {
            "function": {
                "name": "attachments",
                "arguments": {
                    "operation": "read",
                    "attachment": f"attachment:{file.id}",
                },
            }
        }
        return [SimpleNamespace(message={"tool_calls": [call]})]

    monkeypatch.setattr(llm, "get_client", lambda host=None: SimpleNamespace(chat=chat))
    list(
        llm.stream_chat_with_tools(
            [Message(role="user", content="Read the report")],
            "test-model",
            registry=registry,
            capabilities={"tools"},
            model_info={},
            options={"num_ctx": 16384},
        )
    )
    assert json.loads(received[-1])["text"] == content


@pytest.mark.parametrize("vision", [True, False])
def test_llm_reopens_saved_image_with_vision_and_context_headroom(tmp_path, monkeypatch, vision):
    store = SessionStore(tmp_path)
    session = store.create()["id"]
    file = store.add_file(session, "swatch.png", png_bytes(), "image/png", "")
    registry = ToolRegistry()
    registry.register(make_attachment_tool(AttachmentAccess(store, session)))
    received = []

    def chat(**kwargs):
        received.append(kwargs["messages"][-1])
        if len(received) > 1:
            return [SimpleNamespace(message=Message(role="assistant", content="ok"))]
        return [SimpleNamespace(message={"tool_calls": [{"function": {
            "name": "attachments",
            "arguments": {"operation": "read", "attachment": f"attachment:{file.id}"},
        }}]})]

    monkeypatch.setattr(llm, "get_client", lambda host=None: SimpleNamespace(chat=chat))
    events = list(llm.stream_chat_with_tools(
        [Message(role="user", content="Read the saved image")],
        "test-model", registry=registry,
        capabilities={"tools", "vision"} if vision else {"tools"},
        model_info={}, options={"num_ctx": 16384},
    ))
    assert received[1].role == "tool"
    assert bool(received[1].images) is vision
    assert all("media" not in event for event in events if event["type"] == "tool_end")


def test_mcp_schema_and_server_permission_control_file_input(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    session = store.create()["id"]
    file = store.add_file(session, "notes.txt", b"Hello", "text/plain", "")
    name = "mcp__fixture__digest_file"
    tool = {
        "function": {
            "name": name,
            "parameters": {
                "type": "object",
                "properties": {
                    "data": {
                        "type": "string",
                        "contentEncoding": "base64",
                        "contentMediaType": "text/plain",
                        "maxLength": 8,
                    },
                    "comment": {"type": "string", "description": "A Base64 file"},
                    "image": {
                        "type": "string",
                        "contentEncoding": "base64",
                        "contentMediaType": "image/png",
                    },
                    "short": {
                        "type": "string",
                        "contentEncoding": "base64",
                        "contentMediaType": "text/plain",
                        "maxLength": 4,
                    },
                },
            },
        }
    }
    config = {"mcpServers": {"fixture": {"command": "fixture", "allowAttachmentInputs": True}}}
    mcp.save_mcp_config(tmp_path, config)
    exposed = mcp.present_mcp_attachment_tool(tool, config, enabled=True)
    exposed_data = exposed["function"]["parameters"]["properties"]["data"]
    assert "attachment:<file_id>" in exposed_data["description"]
    called = []

    def remote(cfg, full_name, arguments, **kwargs):
        called.append((full_name, arguments))
        return ToolExecutionResult("ok")

    monkeypatch.setattr(mcp, "call_mcp_tool_sync", remote)
    executor = mcp.make_mcp_executor(
        config,
        attachment_access=AttachmentAccess(store, session),
        tool_definitions=[tool],
    )
    reference = f"attachment:{file.id}"
    assert executor(name, {"data": reference}).text == "ok"
    assert called == [(name, {"data": "SGVsbG8="})]
    assert "does not accept" in executor(name, {"comment": reference}).text
    assert "MIME" in executor(name, {"image": reference}).text
    assert "size limit" in executor(name, {"short": reference}).text
    assert "unavailable" in executor(name, {"data": "attachment:" + "0" * 32}).text
    mcp.save_mcp_config(tmp_path, {"mcpServers": {"fixture": {"command": "fixture"}}})
    assert "configuration changed" in executor(name, {"data": reference}).text
    assert len(called) == 1


REAL_MODELS = (
    "glm-5.4:cloud",
    "inkling-2-small:cloud",
    "deepseek-v4.1-flash:cloud",
    "glm-5.3-flash:cloud",
    "qwen3:4b",
    "qwen3-vl:4b",
)

_REQUESTED_REAL_MODEL = os.getenv("OLLAMA_WEB_ATTACHMENT_TEST_MODEL")
if _REQUESTED_REAL_MODEL:
    REAL_MODELS = (_REQUESTED_REAL_MODEL,)


def _chat(app, prompt, file_ids=()):
    local = not app.model.endswith(":cloud")
    with app.client.stream(
        "POST",
        "/api/chat",
        headers=app.headers,
        timeout=210,
        json={
            "session_id": app.session,
            "model": app.model,
            "file_ids": list(file_ids),
            "think": True if local else None,
            "messages": [{"role": "user", "content": f"/no_think\n{prompt}" if local else prompt}],
        },
    ) as stream:
        stream.raise_for_status()
        events = [json.loads(line[6:]) for line in stream.iter_lines() if line.startswith("data: ")]
    with (app.directory / "attachment-smoke.jsonl").open("a", encoding="utf-8") as log:
        for event in events:
            if event["type"] in {"tool_start", "tool_end", "error"}:
                log.write(json.dumps(event, ensure_ascii=False) + "\n")
    assert not [event for event in events if event["type"] == "error"], events
    return events


def _listed_attachment(events, name):
    for event in events:
        if event["type"] != "tool_end" or event["name"] != "attachments":
            continue
        body, _, _ = parse_paged_result(event["result"])
        rows = json.loads(body)
        if isinstance(rows, list):
            for row in rows:
                if row["name"] == name:
                    return row["attachment"]
    pytest.fail(f"The local model did not find {name} with attachments.list")


def _local_read_check(app, sentinel):
    reference = _listed_attachment(
        _chat(app, 'Call attachments now. Arguments: {"operation":"list","name":"archive.txt"}.'),
        "archive.txt",
    )
    access = AttachmentAccess(SessionStore(app.directory), app.session)
    initial = access.run("read", attachment=reference, limit=4100)
    first, more, token = parse_paged_result(initial)
    assert more and token and sentinel not in json.loads(first)["text"]
    call = {"name": "attachments", "arguments": {"operation": "read", "continue_from": token}}
    prompts = (
        "Continue using the attachment tool. Issue the following native tool call, keeping the "
        "token verbatim. Then report the verification code in the tool result.\n<tool_call>\n"
        + json.dumps(call)
        + "\n</tool_call>",
        f"Call attachments now. Set operation to read. Set continue_from to {token} . "
        "Read the returned verification code and answer with that exact code.",
    )
    for prompt in prompts:
        events = _chat(app, prompt)
        pages = [
            json.loads(parse_paged_result(e["result"])[0])
            for e in events
            if e["type"] == "tool_end" and e["name"] == "attachments"
        ]
        if any(
            isinstance(page, dict) and sentinel in page.get("text", "") and not page.get("has_more")
            for page in pages
        ):
            break
    else:
        pytest.fail("The local model did not execute the final attachment read")
    assert sentinel in "".join(e["content"] for e in events if e["type"] == "delta"), events


@pytest.mark.parametrize("model", REAL_MODELS)
@pytest.mark.skipif(
    os.getenv("OLLAMA_WEB_TEST_REAL_ATTACHMENTS") != "1",
    reason="opt-in Ollama calls",
)
def test_real_ollama_attachments(tmp_path, model, monkeypatch):
    host = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")
    local = not model.endswith(":cloud")
    lines = [f"{index}: Synthetic inventory row\n" for index in range(150 if local else 217)]
    sentinel = "NIMBUS-5E12-A493"
    long_text = ("".join(lines) + "Verification code: " + sentinel + "\n").encode()
    mcp_data = b"synthetic payload for this test\n"
    if local:
        signing_key = secrets.token_urlsafe(32)
        monkeypatch.setenv("OLLAMA_WEB_SECRET_KEY", signing_key)
        monkeypatch.setattr(settings, "secret_key", signing_key)
    with running_app(tmp_path, model=model, real_host=host, mcp="attachment") as app:
        if local:
            config = app.client.get("/api/settings").json()
            config["ollama"]["options"].update(num_ctx=16384, temperature=0, num_predict=2500)
            app.client.put("/api/settings", headers=app.headers, json=config).raise_for_status()
        upload = app.client.post(
            f"/api/sessions/{app.session}/files",
            headers=app.headers,
            files=[
                ("files", ("archive.txt", long_text, "text/plain")),
                ("files", ("digest.txt", mcp_data, "text/plain")),
                ("files", ("swatch.png", png_bytes(), "image/png")),
            ],
        )
        upload.raise_for_status()
        files = {file["name"]: file for file in upload.json()["files"]}
        if local:
            _local_read_check(app, sentinel)
        else:
            events = _chat(
                app,
                "Find the saved archive.txt with attachments list. Read it with attachments read, "
                "following next_token until you reach the verification code on the last line. "
                "Return only the verification code.",
            )
            calls = [event for event in events if event["type"] == "tool_start"]
            assert any(
                event["name"] == "attachments" and event["arguments"].get("operation") == "list"
                for event in calls
            ), events
            assert any(
                event["name"] == "attachments" and event["arguments"].get("continue_from")
                for event in calls
            ), events
            assert sentinel in "".join(e["content"] for e in events if e["type"] == "delta"), events

        if local:
            reference = "attachment:" + files["digest.txt"]["id"]
            prompt = (
                "The user requests the SHA-256. Call the native mcp__fixture__digest_file tool "
                f"now, with argument data set to {reference}"
            )
        else:
            prompt = (
                "Find saved digest.txt with attachments list. Use the MCP digest_file tool on the "
                "file's attachment reference to compute SHA-256. Return the exact SHA-256 digest."
            )
        events = _chat(app, prompt)
        digest = hashlib.sha256(mcp_data).hexdigest()
        assert any(e.get("sha256") == digest for e in app.mcp_events()), events
        assert digest in "".join(e["content"] for e in events if e["type"] == "delta"), events

        caps = app.client.get(f"/api/models/{model}/capabilities").json()["capabilities"]
        if "vision" in caps:
            guesses = []
            for prompt in (
                "Look directly at the attached image. What color is the large square? One word.",
                "Look at the attached image. Is the square red, blue, or green? One word.",
            ):
                events = _chat(
                    app,
                    prompt,
                    [files["swatch.png"]["id"]],
                )
                guesses.append(
                    "".join(e["content"].lower() for e in events if e["type"] == "delta")
                )
            log = (tmp_path / "server.log").read_text(encoding="utf-8")
            assert (
                sum("chat stream" in line and "images=1" in line for line in log.splitlines()) == 2
            )
            assert any("red" in answer for answer in guesses), guesses
        elif model == "qwen3:4b":
            events = _chat(
                app, "Explain whether you can see the attached image.", [files["swatch.png"]["id"]]
            )
            answer = "".join(e["content"].lower() for e in events if e["type"] == "delta")
            assert "image" in answer and ("not" in answer or "can't" in answer), events
