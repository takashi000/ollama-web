"""Regression coverage for Ollama credentials, providers, and settings migration."""

import json
from datetime import datetime

import httpx
import pytest
from ollama import ResponseError
from starlette.testclient import TestClient

from ollama_web import llm
from ollama_web.app import create_app
from ollama_web.config import settings
from ollama_web.context_budget import ResultBudget
from ollama_web.ollama_connection import CLOUD_HOST, OllamaConnection, use_connection
from ollama_web.sessions import SessionStore
from ollama_web.settings_store import REMOVED_OPTIONS, load_app_settings, save_app_settings
from ollama_web.tools.registry import default_registry
from ollama_web.tools.scrape import scrape_url
from ollama_web.tools.search import web_search
from tests.support.chat_harness import running_app


def test_settings_migrate_only_removed_options(tmp_path):
    old = {
        "ui": {"language": "en"},
        "ollama": {
            "system_prompt": "keep this",
            "options": {
                "temperature": 0.3, "num_ctx": 8192, "min_p": 0.1,
                **dict.fromkeys(REMOVED_OPTIONS, 1),
            },
        },
        "tools": {"context_usage_limit": 0.7},
    }
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(old), encoding="utf-8")
    result = load_app_settings(tmp_path)
    assert result["ui"] == old["ui"]
    assert result["ollama"]["system_prompt"] == "keep this"
    assert result["ollama"]["options"] == {"temperature": 0.3, "num_ctx": 8192, "min_p": 0.1}
    assert result["tools"] == {
        "context_usage_limit": 0.7, "web_search_provider": "ddgs", "web_fetch_provider": "builtin",
    }
    save_app_settings(tmp_path, result)
    assert json.loads(path.read_text(encoding="utf-8")) == result


def test_settings_key_and_endpoint_routes(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(settings, "ollama_host", "http://authorized.example:11434")
    monkeypatch.setenv("OLLAMA_API_KEY", "fixture-environment-secret")
    path = "/api/settings/ollama-api-key"
    with TestClient(create_app()) as client:
        assert client.get(path).status_code == 401
        login = client.post("/api/auth/login", json={"pin": settings.pin})
        headers = {"X-CSRF-Token": login.headers["x-csrf-token"]}
        assert client.get(path).json() == {"source": "environment"}
        assert client.put(path, json={"api_key": "fixture-runtime-secret"}).status_code == 403
        response = client.put(path, json={"api_key": "fixture-runtime-secret"}, headers=headers)
        assert response.json() == {"source": "runtime"}
        assert response.headers["cache-control"] == "no-store"
        config = client.get("/api/settings").json()
        config["ollama"]["endpoint"] = "https://ollama.com:443/api/"
        for search in ("ddgs", "ollama"):
            for fetch in ("builtin", "ollama"):
                config["tools"].update(web_search_provider=search, web_fetch_provider=fetch)
                response = client.put("/api/settings", json=config, headers=headers)
                assert response.is_success
                assert client.get("/api/settings").json() == response.json()
                assert response.json()["ollama"]["endpoint"] == CLOUD_HOST
        for forbidden in (
            "http://ollama.com", "https://ollama.com.evil.example", "http://169.254.169.254",
            "https://user:password@ollama.com", "https://ollama.com?query=x",
        ):
            config["ollama"]["endpoint"] = forbidden
            assert client.put("/api/settings", json=config, headers=headers).status_code == 400
        config["ollama"]["endpoint"] = settings.ollama_host
        assert client.put("/api/settings", json=config, headers=headers).is_success
        assert client.delete(path, headers=headers).json() == {"source": "environment"}
    assert "fixture-" not in (tmp_path / "settings.json").read_text(encoding="utf-8")
    assert "fixture-" not in (tmp_path / "server.log").read_text(encoding="utf-8")


def test_sdk_bearer_is_limited_to_the_official_cloud(monkeypatch):
    requests = []

    def respond(request):
        requests.append((str(request.url), request.headers.get("authorization")))
        if request.url.host == "ollama.com" and request.url.port is None:
            return httpx.Response(302, headers={"location": "https://other.example/"})
        return httpx.Response(200, json={"models": []})

    actual_client = llm._OllamaClient
    monkeypatch.setenv("OLLAMA_API_KEY", "fixture-environment")
    monkeypatch.setattr(
        llm, "_OllamaClient",
        lambda **kwargs: actual_client(**kwargs, transport=httpx.MockTransport(respond)),
    )
    with use_connection(OllamaConnection(key="fixture-runtime")):
        assert llm.list_models(host="http://127.0.0.1:11434", strict=True) == []
        assert llm.list_models(host="https://other.example", strict=True) == []
        assert llm.list_models(host="https://ollama.com:444", strict=True) == []
        with pytest.raises(ResponseError, match="302"):
            llm.list_models(host=CLOUD_HOST, strict=True)
    assert [auth for _, auth in requests] == [None, None, None, "Bearer fixture-runtime"]


def test_saved_endpoint_reaches_models_page_and_chat_worker(tmp_path):
    with running_app(tmp_path, mode="normal", real_host="http://127.0.0.1:1") as app:
        assert not app.client.get("/api/health").json()["reachable"]
        config = app.client.get("/api/settings").json()
        config["ollama"]["endpoint"] = f"http://127.0.0.1:{app.external.server_port}"
        config["ollama"]["options"]["min_p"] = 0.05
        assert app.client.put("/api/settings", json=config, headers=app.headers).is_success
        assert app.client.get("/api/health").json() == {"reachable": True, "models": ["fixture"]}
        assert app.client.get("/api/models").json() == {"models": ["fixture"]}
        assert "tools" in app.client.get("/api/models/fixture/capabilities").json()["capabilities"]
        assert '<option value="fixture"' in app.client.get("/").text
        response = app.client.post("/api/chat", headers=app.headers, json={
            "session_id": app.session,
            "model": "fixture",
            "messages": [{"role": "user", "content": "hello"}],
        })
        assert '"content": "done"' in response.text
        assert app.requests[0]["options"]["min_p"] == 0.05


def test_chat_round_trips_sent_at_and_cache_counts_in_existing_session(tmp_path):
    with running_app(tmp_path, mode="budget") as app:
        store = SessionStore(tmp_path)
        store.add_message(app.session, "user", "legacy question")
        store.add_message(app.session, "assistant", "legacy reply")
        historical_time = "2026-12-11T23:59:59+09:00"
        store.add_message(app.session, "user", "earlier question", sent_at=historical_time)
        store.add_message(app.session, "assistant", "earlier reply")
        file = store.add_file(app.session, "note.txt", b"sample", "text/plain", "sample")
        session_path = f"/api/sessions/{app.session}"

        for index, cache_count in enumerate((196, 0, None)):
            app.cached_tokens = cache_count
            content = ("today's question", "follow-up", "")[index]
            messages = [{"role": "user", "content": content, "sent_at": "client value"}]
            payload = {"session_id": app.session, "model": "fixture", "messages": messages}
            if not content:
                payload.update(messages=[], file_ids=[file.id])
            response = app.client.post("/api/chat", headers=app.headers, json=payload)
            response.raise_for_status()
            events = [
                json.loads(line.removeprefix("data: "))
                for line in response.text.splitlines() if line.startswith("data: ")
            ]
            assert events[-1]["type"] == "done"
            saved = app.client.get(session_path).json()
            completed = saved["messages"][-1]["token_count"]
            assert saved["token_count"] == completed
            for stats in (events[-1], completed):
                assert stats["prompt_eval_count"] == 200
                assert stats.get("prompt_eval_cached_count") == cache_count
                assert ("prompt_eval_cached_count" in stats) is (cache_count is not None)

            user = saved["messages"][-2]
            assert user["content"] == content
            sent_at = datetime.fromisoformat(user["sent_at"])
            assert sent_at.utcoffset() is not None and sent_at.microsecond == 0
            request = app.requests[index]["messages"]
            assert request[-1]["content"].endswith(f"Sent at: {user['sent_at']}")
            assert request[1] == {"role": "user", "content": "legacy question"}
            assert "sent_at" not in saved["messages"][0]
            assert request[3]["content"] == f"earlier question\n\nSent at: {historical_time}"
            if index:
                previous = app.requests[index - 1]["messages"]
                assert request[:len(previous)] == previous
            if not content:
                assert user["attachments"] == [file.id]


def test_web_providers_use_the_hosted_api_and_keep_pagination(monkeypatch):
    url = "https://93.184.215.14/sample"
    requests = []
    body = "".join(f"{index:010}" for index in range(50))
    snippet = "Long web search content. " * 100

    def respond(request):
        assert request.headers["authorization"] == "Bearer fixture-key"
        requests.append((str(request.url), json.loads(request.content)))
        if request.url.path.endswith("/web_search"):
            return httpx.Response(200, json={
                "results": [{"title": "A page", "url": url, "content": snippet}],
            })
        return httpx.Response(200, json={"content": body, "links": []})

    actual_client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client",
        lambda **kwargs: actual_client(**kwargs, transport=httpx.MockTransport(respond)),
    )
    with use_connection(OllamaConnection(
        host="http://localhost:11434", key="fixture-key",
        web_search_provider="ollama", web_fetch_provider="ollama",
    )):
        result = default_registry().execute("web_search", {"query": "query", "max_results": 17})
        assert json.loads(result) == [{"title": "A page", "href": url, "body": snippet[:800]}]
        page = scrape_url(url, max_chars=100)
        content, footer = page.split("\n---page-info---", 1)
        token = footer.split("next_token: ")[1]
        assert content == body[:100]
        assert scrape_url(url, max_chars=100, continue_from=token).startswith(body[100:200])
        assert scrape_url("http://127.0.0.1:11434/api/tags").startswith("Blocked URL")
        assert scrape_url("https://user:password@93.184.215.14/").startswith("Blocked URL")
    assert "provider changed" in scrape_url(url, continue_from=token)
    assert requests == [
        (CLOUD_HOST + "/api/web_search", {"query": "query", "max_results": 10}),
        (CLOUD_HOST + "/api/web_fetch", {"url": url}),
        (CLOUD_HOST + "/api/web_fetch", {"url": url}),
    ]


def test_long_search_results_keep_json_and_links_within_the_context_budget():
    results = [
        {"title": "A", "href": "https://example.com/a", "body": "token: private-fixture"},
        {"title": "B", "href": "https://example.com/b", "body": '"text"\n' * 150},
    ]
    for budget in (ResultBudget(120), ResultBudget(1500)):
        text = llm._safe_search_result(json.dumps(results), budget)
        parsed = json.loads(text)
        assert budget.fits(text)
        assert [entry["href"] for entry in parsed] == [entry["href"] for entry in results]
        assert parsed[0]["body"] == "token=***"
    assert llm._safe_search_result(json.dumps(results), ResultBudget(1)) == "[]"


@pytest.mark.parametrize(
    "status,match", [(401, "authentication"), (429, "rate limit"), (503, "503")]
)
def test_web_search_errors_never_include_upstream_response(monkeypatch, status, match):
    actual_client = httpx.Client
    transport = httpx.MockTransport(
        lambda request: httpx.Response(status, text="private upstream response")
    )
    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: actual_client(**kwargs, transport=transport)
    )
    with use_connection(OllamaConnection(key="fixture-key", web_search_provider="ollama")):
        result = default_registry().execute("web_search", {"query": "private search terms"})
        assert match in result
        assert "private" not in result
    with use_connection(OllamaConnection(web_search_provider="ollama")):
        with pytest.raises(ValueError, match="Set an Ollama API key"):
            web_search("query")
