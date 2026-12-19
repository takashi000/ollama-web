"""Chat jobs outlive subscribers and own the worker process tree."""

import io
import json
import time
from contextlib import aclosing
from dataclasses import replace

import anyio
import pytest

from ollama_web import chat_worker
from ollama_web.chat_jobs import ChatJob
from ollama_web.config import settings
from ollama_web.sessions import SessionStore
from tests.support.chat_harness import alive, running_app, wait_for
from tests.support.media import wav_bytes
from tests.support.pdf_worker import blocked_pdf_worker, crashing_worker, late_artifact_worker


def _payload(text):
    return {"messages": [{"role": "user", "content": text}]}


def _job_path(app, text, session=None):
    job_id = app.start_chat(_payload(text), session).raise_for_status().json()["job_id"]
    return f"/api/sessions/{session or app.session}/chat-jobs/{job_id}"


def _events(response):
    return (json.loads(line[6:]) for line in response.iter_lines() if line.startswith("data: "))


@pytest.mark.parametrize("mode,mcp", [("llm", None), ("show", None), ("stream", None),
                                      ("mcp", "list"), ("mcp", "call"),
                                      ("mcp", "http-list"), ("mcp", "http-call")])
def test_explicit_stop_reaps_worker_after_subscriber_disconnect(tmp_path, mode, mcp):
    with running_app(tmp_path, mode=mode, mcp=mcp) as app:
        job = _job_path(app, "research")
        with app.client.stream("GET", f"{job}/events") as response:
            events = _events(response)
            assert next(events)["type"] == "snapshot"
            pid = wait_for(lambda: app.worker_pids() and app.worker_pids()[-1])
            if mcp:
                stage = mcp.removeprefix("http-")
                calls = wait_for(lambda: [e for e in app.mcp_events() if e["stage"] == stage])
                descendants = [] if mcp.startswith("http-") else [calls[-1]["pid"]]
                if "child" in calls[-1]:
                    descendants.append(calls[-1]["child"])
            else:
                assert app.entered.wait(20)
                descendants = []
        assert alive(pid)
        started = time.monotonic()
        assert app.client.post(f"{job}/cancel", headers=app.headers).json()["state"] == "stopping"
        terminal = list(_events(app.client.get(f"{job}/events")))[-1]
        assert terminal["state"] == "interrupted"
        assert all(not alive(p) for p in [pid, *descendants])
        assert time.monotonic() - started < 3
        session_path = f"/api/sessions/{app.session}"
        saved = app.client.get(session_path).json()
        assert saved["active_chat_job"] is None
        assert saved["messages"][0]["chat_status"] == "interrupted"
        repeated = app.client.post(f"{job}/cancel", headers=app.headers)
        assert repeated.json()["state"] == "interrupted"
        app.release.set()
        assert app.client.get(session_path).json() == saved
        if app.mcp_process:
            assert app.mcp_process.poll() is None


def test_reconnect_and_submission_retry_keep_a_single_worker(tmp_path):
    with running_app(tmp_path, mode="stream") as app:
        session = f"/api/sessions/{app.session}"
        path = f"{session}/chat-jobs"
        payload = {**_payload("first"), "submission_id": "a" * 32}
        accepted = app.client.post(path, headers=app.headers, json=payload)
        assert accepted.status_code == 202
        job_id = accepted.json()["job_id"]
        job = f"{path}/{job_id}"
        with app.client.stream("GET", f"{job}/events") as response:
            assert any(e.get("content") == "partial" for e in _events(response))
        assert app.client.post(path, headers=app.headers, json=payload).json()["job_id"] == job_id
        assert app.start_chat(_payload("parallel")).status_code == 409
        assert app.client.post("/api/chat", headers=app.headers, json=payload).status_code == 404
        assert len(app.worker_pids()) == 1 and alive(app.worker_pids()[0])
        assert app.client.get(session).json()["messages"][0]["content"] == "first"

        with app.client.stream("GET", f"{job}/events") as response:
            events = _events(response)
            snapshot = next(events)
            assert snapshot["content"] == "partial"
            app.release.set()
            tail = list(events)
        assert [e["content"] for e in tail if e["type"] == "delta"] == ["LATE"]
        assert tail[-1]["state"] == "completed"
        saved = app.client.get(session).json()
        assert [m["content"] for m in saved["messages"]] == ["first", "partialLATE"]
        assert "_chat_job" not in saved["messages"][0]

        app.mode = "normal"
        assert app.chat(_payload("second")).is_success
        assert [m["role"] for m in app.requests[-1]["messages"]] == [
            "system", "user", "assistant", "user",
        ]
        assert app.client.post(path, headers=app.headers, json=payload).json()["job_id"] == job_id
        assert len(app.worker_pids()) == 2


def test_disconnect_before_first_output_still_saves_answer(tmp_path):
    with running_app(tmp_path, mode="llm") as app:
        job = _job_path(app, "wait for the answer")
        with app.client.stream("GET", f"{job}/events") as response:
            assert next(_events(response))["content"] == ""
            assert app.entered.wait(20)
        app.release.set()
        assert list(_events(app.client.get(f"{job}/events")))[-1]["state"] == "completed"
        saved = app.client.get(f"/api/sessions/{app.session}").json()
        assert [m["content"] for m in saved["messages"]] == ["wait for the answer", "done"]


def test_slow_subscriber_gets_a_fresh_snapshot_without_duplicate_deltas():
    async def run():
        job = ChatJob("job", "session")
        async with aclosing(job.stream()) as stream:
            initial = json.loads((await anext(stream)).decode().removeprefix("data: "))
            assert initial["sequence"] == 0
            for _ in range(130):
                job.accept({"type": "delta", "content": "a"}, 1000)
            snapshot = json.loads((await anext(stream)).decode().removeprefix("data: "))
            assert snapshot["type"] == "snapshot"
            assert snapshot["sequence"] == 130
            assert snapshot["content"] == "a" * 130
            job.accept({"type": "delta", "content": "b"}, 1000)
            tail = json.loads((await anext(stream)).decode().removeprefix("data: "))
            assert tail == {"type": "delta", "content": "b", "sequence": 131}

    anyio.run(run)


def test_stop_does_not_affect_another_session(tmp_path):
    with running_app(tmp_path, mode="llm") as app:
        other = app.client.post("/api/sessions", headers=app.headers).json()["id"]
        first = _job_path(app, "first")
        wait_for(lambda: len(app.worker_pids()) == 1)
        second = _job_path(app, "second", other)
        wait_for(lambda: len(app.worker_pids()) == 2)
        first_pid, second_pid = app.worker_pids()
        first_id = first.rsplit("/", 1)[-1]
        assert app.client.get(
            f"/api/sessions/{other}/chat-jobs/{first_id}/events",
        ).status_code == 404
        app.client.post(f"{first}/cancel", headers=app.headers).raise_for_status()
        assert list(_events(app.client.get(f"{first}/events")))[-1]["state"] == "interrupted"
        assert not alive(first_pid)
        assert alive(second_pid)
        app.release.set()
        assert list(_events(app.client.get(f"{second}/events")))[-1]["state"] == "completed"


@pytest.mark.parametrize("clear", [True, False])
def test_clearing_or_deleting_stops_job_and_drops_late_output(tmp_path, clear):
    with running_app(tmp_path, mode="stream") as app:
        session = f"/api/sessions/{app.session}"
        job = _job_path(app, "pending")
        with app.client.stream("GET", f"{job}/events") as response:
            assert any(e.get("content") == "partial" for e in _events(response))
        pid = app.worker_pids()[0]
        assert app.client.delete(
            f"{session}/messages" if clear else session, headers=app.headers,
        ).is_success
        app.release.set()
        assert not alive(pid)
        assert app.client.get(f"{job}/events").status_code == 404
        saved = app.client.get(session)
        if clear:
            assert saved.json()["messages"] == []
            assert "token_count" not in saved.json()
            assert saved.json()["active_chat_job"] is None
        else:
            assert saved.status_code == 404


def test_startup_recovers_unfinished_chat_record(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create()
    store.add_message(session["id"], "user", "interrupted by restart")
    session = store.get(session["id"])
    session["messages"][0]["_chat_job"] = {
        "job_id": "b" * 32, "submission_id": "c" * 32, "state": "running",
    }
    store.save(session)
    with running_app(tmp_path, mode="normal") as app:
        path = f"/api/sessions/{session['id']}"
        restored = app.client.get(path).json()
        assert restored["active_chat_job"] is None
        assert restored["messages"][0]["chat_status"] == "interrupted"
        assert app.start_chat(_payload("new question"), session["id"]).status_code == 202


def test_non_cooperative_pdf_parser_is_killed(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_worker, "_child", blocked_pdf_worker)
    with running_app(tmp_path, mode="normal") as app:
        store = SessionStore(tmp_path)
        attachment = store.add_file(app.session, "slow.pdf", b"%PDF", "application/pdf", "")
        runtime = replace(settings, data_dir=str(tmp_path), ollama_host=app.host)
        marker = tmp_path / "parser.pid"
        payload = {"messages": [{"role": "user", "content": "read"}],
                   "file_ids": [attachment.id], "marker": str(marker)}

        async def run():
            async with anyio.create_task_group() as group:
                async def consume():
                    events = chat_worker.worker_events(runtime, store, payload, app.session)
                    async for _event in events:
                        pass

                group.start_soon(consume)
                with anyio.fail_after(20):
                    while not marker.exists():
                        await anyio.sleep(0.01)
                started = time.monotonic()
                group.cancel_scope.cancel()
            assert time.monotonic() - started < 3

        anyio.run(run)
        assert not alive(int(marker.read_text()))


def test_generated_file_from_an_old_session_generation_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_worker, "_child", late_artifact_worker)
    store = SessionStore(tmp_path)
    session_id = store.create()["id"]
    release = tmp_path / "release"

    async def run():
        async with aclosing(chat_worker.worker_events(
            replace(settings, data_dir=str(tmp_path)), store, {"release": str(release)}, session_id,
        )) as events:
            assert (await anext(events))["type"] == "status"
            store.clear_messages(session_id)
            release.touch()
            assert (await anext(events))["type"] == "error"

    anyio.run(run)
    assert store.list_files(session_id) == []


def test_worker_transfers_media_without_changing_public_schema(tmp_path):
    with running_app(tmp_path, mode="mcp-normal", mcp="media") as app:
        response = app.chat({
            "messages": [{"role": "user", "content": "audio"}],
        })
        assert response.status_code == 200
        assert '"media":' in response.text
        session = app.client.get(f"/api/sessions/{app.session}").json()
        assert [m["role"] for m in session["messages"]] == ["user", "assistant"]
        file = session["files"][0]
        assert session["messages"][-1]["attachments"] == [file["id"]]
        assert app.client.get(
            f"/api/sessions/{app.session}/files/{file['id']}/content"
        ).content == wav_bytes()
        assert "run_id" not in response.text


def test_worker_can_read_existing_pdf_attachment(tmp_path):
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    document = io.BytesIO()
    writer.write(document)
    with running_app(tmp_path, mode="normal") as app:
        store = SessionStore(tmp_path)
        file = store.add_file(
            app.session, "attached.pdf", document.getvalue(), "application/pdf", "",
        )
        response = app.chat({
            "messages": [{"role": "user", "content": "read"}],
            "file_ids": [file.id],
        })
        assert '"content": "done"' in response.text
        assert f'uri="attachment:{file.id}"' in app.requests[-1]["messages"][-1]["content"]


def test_unexpected_worker_exit_reports_error(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_worker, "_child", crashing_worker)
    store = SessionStore(tmp_path)
    events = []

    async def run():
        async for event in chat_worker.worker_events(
            replace(settings, data_dir=str(tmp_path)), store, {}, None,
        ):
            events.append(event)

    anyio.run(run)
    assert events[0]["type"] == "error"
    assert events[-1] == {"type": "done"}
