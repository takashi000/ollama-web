"""Attachment references are resolved only for the opted-in agent_run.files contract."""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import time
from copy import deepcopy
from pathlib import Path

import pytest

from ollama_web import mcp
from ollama_web.config import settings
from ollama_web.sessions import SessionStore
from ollama_web.tools.attachments import AttachmentAccess
from ollama_web.tools.registry import ToolExecutionResult
from tests.support.chat_harness import running_app
from tests.test_attachments import _chat

_NAME = "mcp__agent-mcp__agent_run"
_TOOL = {
    "function": {
        "name": _NAME,
        "parameters": {
            "type": "object",
            "properties": {
                "request": {"type": "string"},
                "files": {"type": ["array", "null"], "items": {
                    "type": ["object", "null"],
                    "properties": {
                        "name": {"type": ["string", "null"]},
                        "data_base64": {"type": ["string", "null"]},
                    },
                    "required": ["name", "data_base64"],
                }},
            },
            "required": ["request"],
        },
    },
}
_OLD_NAME = "mcp__agent-mcp__digest_file"
_OLD_TOOL = {"function": {"name": _OLD_NAME, "parameters": {
    "type": "object", "properties": {
        "data": {"type": "string", "contentEncoding": "base64", "contentMediaType": "text/plain"},
    },
}}}


@pytest.fixture
def agent_files(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    access = AttachmentAccess(store, store.create()["id"])
    server = {
        "url": "http://localhost:8082/mcp",
        "allowAttachmentInputs": True,
        "allowAgentRunFiles": True,
    }
    config = {"mcpServers": {"agent-mcp": server}}
    calls = []

    def record(_config, name, arguments, **kwargs):
        calls.append((name, arguments, kwargs))
        return ToolExecutionResult("ok")

    monkeypatch.setattr(mcp, "call_mcp_tool_sync", record)

    def execute(tool=_TOOL):
        mcp.save_mcp_config(tmp_path, config)
        return mcp.make_mcp_executor(
            config, attachment_access=access, tool_definitions=[tool, _OLD_TOOL],
        )

    def original(name, data=b"hello", *, source="upload", sid=access.session_id):
        file = store.add_file(sid, name, data, "", "", source)
        return "attachment:" + file.id

    return access, server, config, calls, execute, original


def test_agent_run_exposes_references_and_sends_ordered_originals(agent_files):
    _, _, config, calls, execute, original = agent_files
    exposed = mcp.present_mcp_attachment_tool(_TOOL, config, enabled=True)
    schema = exposed["function"]["parameters"]
    assert schema["required"] == ["request"]
    assert schema["properties"]["files"]["items"]["type"] == "string"
    assert "data_base64" not in str(schema)
    refs = [original("Second.bin", b"\x00\xef"), original("first.txt", b"exact\n")]
    assert execute()(_NAME, {"request": "Read", "files": refs}).text == "ok"
    assert len(calls) == 1
    parameters = calls[0][1]
    assert parameters["request"] == "Read"
    assert [f["name"] for f in parameters["files"]] == ["Second.bin", "first.txt"]
    assert [base64.b64decode(f["data_base64"]) for f in parameters["files"]] == [
        b"\x00\xef", b"exact\n",
    ]
    assert "data_base64" in str(_TOOL)


def test_legacy_conversion_is_retired_and_normal_calls_work(agent_files):
    _, _, config, calls, execute, original = agent_files
    assert mcp.present_mcp_attachment_tool(_OLD_TOOL, config, enabled=True) == _OLD_TOOL
    executor = execute()
    ref = original("report.txt")
    assert "does not accept" in executor(_OLD_NAME, {"data": ref}).text
    assert "only in agent_run.files" in executor(_NAME, {"files": [ref], "request": ref}).text
    assert "only attachment:" in executor(_NAME, {"files": [{"data_base64": ref}]}).text
    assert not calls
    for args in ({"request": "ok"}, {"files": None}, {"files": []}):
        assert executor(_NAME, args).text == "ok"
    assert executor(_OLD_NAME, {"data": "dGVzdA=="}).text == "ok"
    assert len(calls) == 4


@pytest.mark.parametrize("flag", ["allowAgentRunFiles", "allowAttachmentInputs"])
def test_agent_run_requires_both_server_permissions(agent_files, flag):
    _, server, config, calls, execute, original = agent_files
    server[flag] = False
    exposed = mcp.present_mcp_attachment_tool(_TOOL, config, enabled=True)
    assert "attachment:<file_id>" not in str(exposed)
    assert "error" in execute()(_NAME, {"files": [original("a.txt")]}).text
    assert not calls


def test_only_remote_originals_require_additional_permission(agent_files):
    _, server, _, calls, execute, original = agent_files
    remote = original("remote.txt", source="fetch")
    local = original("local.txt")
    assert "URL attachments" in execute()(_NAME, {"files": [local, remote]}).text
    assert not calls
    server["allowUrlAttachmentInputs"] = True
    assert execute()(_NAME, {"files": [local, remote]}).text == "ok"


def test_agent_run_rejects_incompatible_schema_and_changed_live_configuration(agent_files):
    access, _, config, calls, execute, original = agent_files
    args = {"files": [original("a.txt")]}
    incompatible = deepcopy(_TOOL)
    incompatible["function"]["parameters"]["properties"]["files"]["items"].pop("required")
    presented = mcp.present_mcp_attachment_tool(incompatible, config, enabled=True)
    assert "files" not in presented["function"]["parameters"]["properties"]
    assert "Unsupported" in execute(incompatible)(_NAME, args).text
    executor = execute()
    mcp.save_mcp_config(access.store.data_dir, {})
    assert "configuration changed" in executor(_NAME, args).text
    assert not calls


@pytest.mark.parametrize("filename", [
    "", ".", "..", "nested/file", "nested\\file", "file:stream", "file.", "file ",
    "bad\x00file", "LPT1.txt", "con .txt", "COM\u00b9", "CONIN$",
])
def test_agent_run_rejects_unsafe_filenames_before_send(agent_files, filename):
    _, _, _, calls, execute, original = agent_files
    assert "unsafe" in execute()(_NAME, {"files": [original(filename)]}).text
    assert not calls


def test_agent_run_rejects_duplicate_unavailable_and_excess_files(agent_files):
    access, _, _, calls, execute, original = agent_files
    executor = execute()
    first = original("Caf\u00e9.txt")
    duplicate = original("CAFE\u0301.TXT")
    other = original("other.txt", sid=access.store.create()["id"])
    deleted = original("removed.txt")
    assert access.store.remove_file(access.session_id, deleted.split(":")[1])
    for refs, expected in [
        ([first, duplicate], "Duplicate"),
        ([first, other], "unavailable"),
        ([first, deleted], "unavailable"),
        ([first] * 17, "up to 16"),
    ]:
        assert expected in executor(_NAME, {"files": refs}).text
    assert not calls


def test_agent_run_checks_individual_and_aggregate_bytes(agent_files, monkeypatch):
    _, _, _, calls, execute, original = agent_files
    monkeypatch.setattr(settings, "max_upload_mb", 1)
    executor = execute()
    big = original("big.bin", b"\x00" * (1024 * 1024 + 1))
    bounded = original("small.bin", b"\x00" * 600_000)
    other = original("other.bin", b"\x01" * 600_000)
    assert "size limit" in executor(_NAME, {"files": [big]}).text
    assert "size limit" in executor(_NAME, {"files": [bounded, other]}).text
    assert not calls


@pytest.mark.parametrize("model", ["glm-5.4:cloud", "qwen3.5:2b"])
@pytest.mark.skipif(
    os.getenv("OLLAMA_WEB_TEST_REAL_AGENT_MCP") != "1", reason="live agent-mcp calls",
)
def test_real_agent_mcp_from_chat(tmp_path, model):
    live = mcp.load_mcp_config(Path("data"))["mcpServers"]["agent-mcp"]
    server = {**live, "allowAttachmentInputs": True, "allowAgentRunFiles": True}
    config = {"mcpServers": {"agent-mcp": server}}
    host = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")
    status_tool = "mcp__agent-mcp__agent_status"
    with running_app(tmp_path, model=model, real_host=host) as app:
        mcp.save_mcp_config(tmp_path, config)
        options = app.client.get("/api/settings").json()
        options["ollama"]["options"].update(num_ctx=16384, temperature=0, num_predict=1200)
        app.client.put("/api/settings", headers=app.headers, json=options).raise_for_status()
        for count in (1, 2):
            created = app.client.post("/api/sessions", headers=app.headers)
            created.raise_for_status()
            app.session = created.json()["id"]
            payloads = {
                f"sample-{count}-{i}.txt": "CHECK-" + secrets.token_hex(6).upper()
                for i in range(count)
            }
            uploaded = app.client.post(
                f"/api/sessions/{app.session}/files", headers=app.headers,
                files=[("files", (name, value.encode() + b"\n", "text/plain"))
                       for name, value in payloads.items()],
            )
            uploaded.raise_for_status()
            expected = {
                file["name"]: "attachment:" + file["id"] for file in uploaded.json()["files"]
            }
            listed = _chat(
                app, 'Call native attachments with {"operation":"list","name":"sample-"}. '
                "List the saved filenames only.",
            )
            references = {}
            for event in listed:
                if event["type"] == "tool_end" and event["name"] == "attachments":
                    rows = json.loads(event["result"])
                    if isinstance(rows, list):
                        references.update({row["name"]: row["attachment"] for row in rows})
            assert references == expected, listed
            work = {
                "request": (
                    "Read the supplied files, in name order. Return just their first lines "
                    "verbatim, one per line. Do not use the network or modify files."
                ),
                "files": [references[name] for name in payloads],
            }
            events = _chat(
                app, "Call the native mcp__agent-mcp__agent_run tool once using these exact "
                f"JSON arguments: {json.dumps(work)}. "
                "For this chat reply, report only the submitted task ID; do not poll yet.",
            )
            arguments = None
            submitted = []
            for event in events:
                if event.get("name") != _NAME:
                    continue
                if event["type"] == "tool_start":
                    arguments = event["arguments"]
                elif event["type"] == "tool_end":
                    output = json.loads(event["result"]).get("result")
                    if output:
                        submitted.append((arguments, output))
            assert len(submitted) == 1, events
            arguments, output = submitted[0]
            assert arguments["files"] == work["files"]
            ids = dict(re.findall(r"(?m)^(task_id|session_id):\s*([0-9a-f-]+)", output))
            assert set(ids) == {"task_id", "session_id"}, submitted
            deadline = time.monotonic() + 150
            while True:
                status = json.loads(mcp.call_mcp_tool_sync(config, status_tool, ids).text)["result"]
                if re.search(r"(?m)^status:\s*(completed|failed|cancelled)\b", status):
                    break
                assert time.monotonic() < deadline, status
                time.sleep(2)
            assert "status: completed" in status, status
            assert set(re.findall(r"CHECK-[0-9A-F]{12}", status)) == set(payloads.values()), status
            final = _chat(
                app, "Call native mcp__agent-mcp__agent_status with "
                f"task_id {ids['task_id']} and session_id {ids['session_id']}. "
                "Return each distinct CHECK code verbatim, one per line, with no formatting. "
                "Remove repeats that the task may have printed.",
            )
            assert any(
                event["type"] == "tool_end" and event["name"] == status_tool for event in final
            )
            answer = "".join(event["content"] for event in final if event["type"] == "delta")
            assert sorted(re.findall(r"CHECK-[0-9A-F]{12}", answer)) == sorted(payloads.values())
