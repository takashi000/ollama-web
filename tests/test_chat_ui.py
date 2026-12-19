"""Playwright exercises chat interactions against the real HTTP app."""

import os
import re
import time

import pytest

from tests.support.chat_harness import alive, running_app, wait_for

pytestmark = pytest.mark.ui


@pytest.fixture
def browser_page(tmp_path):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        context.tracing.start(screenshots=True, snapshots=True, sources=True)
        page = context.new_page()
        yield page
        page.screenshot(path=str(tmp_path / "last-screen.png")) if not page.is_closed() else None
        context.tracing.stop(path=str(tmp_path / "trace.zip"))
        browser.close()


def login(page, app):
    page.goto(app.url)
    page.locator("#pin-input").fill("123456")
    page.locator("#login-form button").click()
    page.locator("#model-select option").first.wait_for(state="attached")


def test_mcp_attachment_permissions_use_existing_controls(tmp_path, browser_page):
    from playwright.sync_api import expect

    page = browser_page
    with running_app(tmp_path, mode="normal", mcp="empty") as app:
        login(page, app)
        page.on("dialog", lambda dialog: dialog.accept())
        page.locator("#mcp-settings-btn").click()
        expect(page.locator(".mcp-allow-agent-files")).to_have_count(0)
        url_permission = page.locator(".mcp-allow-url-attachments")
        expect(url_permission).to_be_disabled()
        page.locator(".mcp-allow-attachments").check()
        url_permission.check()
        with page.expect_response(
            lambda res: res.request.method == "PUT" and res.url.endswith("/api/mcp/servers"),
        ) as response:
            page.locator("#mcp-save-btn").click()
        server = response.value.json()["mcpServers"]["fixture"]
        assert server["allowAttachmentInputs"] is True
        assert server["allowUrlAttachmentInputs"] is True
        assert "allowAgentRunFiles" not in server


def test_saved_files_panel_is_removed_and_new_upload_still_attaches(tmp_path, browser_page):
    from playwright.sync_api import expect

    page = browser_page
    with running_app(tmp_path / "app", mode="normal") as app:
        app.client.post(
            f"/api/sessions/{app.session}/files", headers=app.headers,
            files={"files": ("saved.txt", b"saved document", "text/plain")},
        ).raise_for_status()
        login(page, app)
        page.locator(f'[data-id="{app.session}"]').click()
        expect(page.locator("#saved-files")).to_have_count(0)
        with page.expect_response("**/api/sessions/*/files") as uploaded:
            page.locator('input[type="file"]').set_input_files({
                "name": "new.txt", "mimeType": "text/plain", "buffer": b"new document",
            })
        file_id = uploaded.value.json()["files"][0]["id"]
        expect(page.locator("#attachments")).to_contain_text("new.txt")
        with page.expect_request("**/api/sessions/*/chat-jobs") as request:
            page.locator("#send-btn").click()
        assert request.value.post_data_json["file_ids"] == [file_id]


def test_ollama_settings_switch_providers_and_refresh_models(tmp_path, browser_page):
    from playwright.sync_api import expect

    page = browser_page
    with running_app(tmp_path / "app", mode="normal") as app:
        login(page, app)
        page.locator("#general-settings-btn").click()
        page.locator("#open-tools-settings").click()
        search = page.locator("#settings-ollama-web-search")
        web_fetch = page.locator("#settings-ollama-web-fetch")
        expect(search).not_to_be_checked()
        expect(web_fetch).not_to_be_checked()
        search.check()
        with page.expect_response(lambda response: response.request.method == "PUT") as response:
            page.locator("#settings-save-btn").click()
        assert response.value.json()["tools"]["web_search_provider"] == "ollama"
        assert response.value.json()["tools"]["web_fetch_provider"] == "builtin"

        page.locator("#settings-modal-close").click()
        page.reload()
        with page.expect_response("**/api/settings"):
            page.locator("#general-settings-btn").click()
        page.locator("#open-tools-settings").click()
        expect(search).to_be_checked()
        expect(web_fetch).not_to_be_checked()

        page.locator("#settings-back-btn").click()
        page.locator("#open-ollama-settings").click()
        expect(page.locator('[data-option="typical_p"]')).to_have_count(0)
        page.route("**/api/models", lambda route: route.fulfill(json={"models": ["cloud-fixture"]}))
        page.route("**/api/models/cloud-fixture/capabilities",
                   lambda route: route.fulfill(json={"capabilities": []}))
        key = page.locator("#settings-ollama-api-key")
        key.fill("fixture-key")
        page.locator("#settings-api-key-register").click()
        expect(page.locator("#settings-api-key-source")).to_have_text("Registered in this app")
        expect(key).to_have_value("")
        page.locator("#settings-ollama-endpoint").fill("https://ollama.com/api")
        page.locator("#settings-save-btn").click()
        expect(page.locator("#settings-ollama-endpoint")).to_have_value("https://ollama.com")
        expect(page.locator("#model-select")).to_have_value("cloud-fixture")


@pytest.mark.parametrize("language", ["ja", "en"])
def test_enter_inserts_newlines_and_button_sends(tmp_path, browser_page, language):
    from playwright.sync_api import expect

    page = browser_page
    with running_app(tmp_path / "app", mode="normal") as app:
        config = app.client.get("/api/settings").json()
        config["ui"]["language"] = language
        assert app.client.put("/api/settings", headers=app.headers, json=config).is_success
        login(page, app)
        chat_requests = []
        page.on("request", lambda request: chat_requests.append(request)
                if request.url.endswith("/chat-jobs") else None)
        input_box = page.locator("#input")
        expect(input_box).to_have_attribute(
            "placeholder",
            "メッセージを入力… (Enter で改行 / 送信ボタンで送信)"
            if language == "ja"
            else "Type a message… (Enter for newline / Send button to send)",
        )
        # Cross the responsive boundary in both directions without reloading.
        for width in [320, 390, 520, 768, 769, 1280, 390]:
            page.set_viewport_size({"width": width, "height": 800})
            input_box.fill("first")
            input_box.press("End")
            input_box.press("Enter")
            input_box.press("Shift+Enter")
            input_box.press("a")
            expect(input_box).to_have_value("first\n\na")
            expect(page.locator(".message.user")).to_have_count(0)
            assert not chat_requests
            input_bounds = input_box.bounding_box()
            for selector in [".attach-btn", "#send-btn", "#cancel-btn"]:
                bounds = page.locator(selector).bounding_box()
                assert bounds["y"] == pytest.approx(input_bounds["y"], abs=1)
                assert bounds["height"] == pytest.approx(input_bounds["height"], abs=1)
                assert bounds["x"] >= 0
                assert bounds["x"] + bounds["width"] <= width
            assert input_bounds["width"] > 0
            assert input_bounds["x"] >= 0
            assert input_bounds["x"] + input_bounds["width"] <= width
            if width <= 768:
                assert input_bounds["height"] == 56
                assert input_box.evaluate(
                    """el => {
                        const style = getComputedStyle(el);
                        const contentHeight = el.clientHeight
                            - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom);
                        return contentHeight >= parseFloat(style.lineHeight) * 2;
                    }"""
                )
        page.locator("#send-btn").click()
        expect(page.locator(".message.assistant .body")).to_have_text("done")
        expect(input_box).to_have_value("")
        assert len(chat_requests) == 1
        sessions = app.client.get("/api/sessions").json()["sessions"]
        session = app.client.get(f"/api/sessions/{sessions[0]['id']}").json()
        assert [m["content"] for m in session["messages"] if m["role"] == "user"] == [
            "first\n\na",
        ]


@pytest.mark.parametrize("language", ["ja", "en"])
def test_context_usage_header_fits_mobile_and_desktop(tmp_path, browser_page, language):
    from playwright.sync_api import expect

    page = browser_page
    model = "hf.co/example/a-model-with-a-very-long-name-for-layout-testing:cloud"
    with running_app(tmp_path / "app", mode="budget", model=model) as app:
        config = app.client.get("/api/settings").json()
        config["ui"]["language"] = language
        assert app.client.put("/api/settings", headers=app.headers, json=config).is_success
        login(page, app)
        widths = [320, 390, 520, 768, 1024, 1280]

        def assert_fits():
            for selector in (
                "header",
                ".controls",
                "#model-select",
                "#clear-btn",
                "#token-gauge",
                "#context-budget",
                ".think-toggle",
            ):
                element = page.locator(selector)
                if element.is_visible():
                    box = element.bounding_box()
                    assert box["x"] >= -1, (selector, box)
                    assert box["x"] + box["width"] <= page.viewport_size["width"] + 1, (
                        selector,
                        box,
                    )
            assert page.locator("#model-select").bounding_box()["width"] >= 80
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        for width in widths:
            page.set_viewport_size({"width": width, "height": 800})
            assert_fits()
        page.locator("#input").fill("hello")
        page.locator("#send-btn").click()
        expect(page.locator("#context-budget")).to_be_visible()
        expect(page.locator("#chat")).to_contain_text("done")
        expect(page.locator("#budget-usage, .budget-label")).to_have_count(0)
        expect(page.locator("#token-gauge")).to_have_count(1)
        for width in widths:
            page.set_viewport_size({"width": width, "height": 800})
            assert_fits()
            summary = page.locator("#token-gauge")
            expect(summary).to_have_accessible_name(re.compile(r".+: \d+%"))
            expect(summary.locator(".gauge-text")).to_have_text(re.compile(r"^\d+%$"))
            assert summary.bounding_box()["width"] >= 44
            assert summary.bounding_box()["height"] >= 44
            summary.click()
            expect(page.locator("#budget-details")).to_be_visible()
            box = page.locator("#budget-details").bounding_box()
            assert box["x"] >= -1
            assert box["x"] + box["width"] <= width + 1
            summary.click()
        summary.focus()
        summary.press("Enter")
        expect(page.locator("#budget-details")).to_be_visible()
        summary.press("Enter")
        expect(page.locator("#budget-details")).to_be_hidden()
        page.set_viewport_size({"width": 390, "height": 800})
        page.locator("#context-budget summary").click()
        page.screenshot(path=str(tmp_path / "mobile-context-usage.png"), animations="disabled")


@pytest.mark.parametrize("language,label", [("en", "Context usage"), ("ja", "コンテキスト使用率")])
def test_dynamic_budget_settings_and_saved_display(tmp_path, browser_page, language, label):
    from playwright.sync_api import expect

    page = browser_page
    with running_app(tmp_path / "app", mode="budget", model="fixture:cloud") as app:
        app.cached_tokens = 196
        cache_label = (
            "キャッシュヒット率（最終推論）" if language == "ja"
            else "Cache hit rate (final inference)"
        )
        cache_unit = "トークン" if language == "ja" else "tokens"
        cache_details = f"{cache_label}: 98% (196 / 200 {cache_unit})"
        config = app.client.get("/api/settings").json()
        config["ui"]["language"] = language
        assert app.client.put("/api/settings", headers=app.headers, json=config).is_success
        login(page, app)
        page.locator("#general-settings-btn").click()
        page.locator("#open-ollama-settings").click()
        expect(page.locator('[data-settings-screen="ollama"] [data-budget]')).to_have_count(0)
        expect(page.locator('[data-settings-screen="ollama"] input[type="range"]')).to_have_count(2)
        page.locator("#settings-back-btn").click()
        page.locator("#open-tools-settings").click()
        cutoff_label = "ツール取得の停止ライン" if language == "ja" else "Tool retrieval cutoff"
        expect(page.locator('label[for="settings-context-usage-limit"]')).to_contain_text(
            cutoff_label,
        )
        limit = page.locator("#settings-context-usage-limit")
        expect(limit).to_have_value("80")
        expect(page.locator('[data-settings-screen="tools"] input[type="range"]')).to_have_count(1)
        expect(page.locator('[data-settings-screen="tools"] [role="switch"]')).to_have_count(2)
        limit.fill("70")
        limit.dispatch_event("input")
        expect(page.locator("#context-usage-limit-value")).to_have_text("70%")
        # Saving tools must ignore invalid, unsaved Ollama form values.
        page.locator('[data-option="num_predict"]').evaluate("el => el.value = '1.5'")
        page.locator("#settings-save-btn").click()
        expect(page.locator("#settings-status")).to_contain_text(
            "保存しました" if language == "ja" else "Settings saved."
        )
        saved = app.client.get("/api/settings").json()
        assert saved["tools"] == {**config["tools"], "context_usage_limit": 0.7}
        assert saved["ollama"] == config["ollama"]
        assert "tool_budget" not in saved
        page.locator("#settings-modal-close").click()
        page.locator("#input").fill("hello")
        page.locator("#send-btn").click()
        expect(page.locator("#chat")).to_contain_text("done")
        expect(page.locator("#context-budget")).to_be_visible()
        expect(page.locator("#token-gauge")).to_have_accessible_name(re.compile(re.escape(label)))
        page.locator("#context-budget summary").click()
        expect(page.locator("#budget-details")).to_contain_text("65,536")
        expect(page.locator("#budget-details")).to_contain_text("70%")
        expect(page.locator("#budget-details")).to_contain_text(cutoff_label + ": 70%")
        expect(page.locator("#budget-details")).not_to_contain_text("20% / 10%")
        expect(page.locator("#budget-details")).to_contain_text(cache_details)
        expect(page.locator(".message.user .body")).to_have_text("hello")
        page.reload()
        page.locator("#session-list li").filter(has_text="hello").click()
        expect(page.locator("#context-budget")).to_be_visible()
        page.locator("#context-budget summary").click()
        expect(page.locator("#budget-details")).to_contain_text("65,536")
        expect(page.locator("#budget-details")).to_contain_text(cache_details)
        sessions = app.client.get("/api/sessions").json()
        session_list = sessions if isinstance(sessions, list) else sessions["sessions"]
        session = app.client.get(f"/api/sessions/{session_list[0]['id']}").json()
        assert session["token_count"]["num_ctx"] == 65536
        assert session["token_count"]["requested_num_ctx"] == 8192
        other = app.client.post("/api/sessions", headers=app.headers).json()
        page.evaluate("id => selectSession(id)", other["id"])
        expect(page.locator("#context-budget")).to_be_hidden()
        page.evaluate("id => selectSession(id)", session["id"])
        page.locator("#token-gauge").press("Enter")
        expect(page.locator("#budget-details")).to_contain_text(cache_details)
        page.locator("#clear-btn").click()
        expect(page.locator("#context-budget")).to_be_hidden()
        assert "token_count" not in app.client.get(f"/api/sessions/{session['id']}").json()


def test_context_gauge_tap_and_legacy_token_counts(tmp_path, browser_page):
    from playwright.sync_api import expect

    context = browser_page.context.browser.new_context(
        viewport={"width": 390, "height": 800},
        has_touch=True,
    )
    try:
        page = context.new_page()
        with running_app(tmp_path / "app", mode="budget", model="fixture:cloud") as app:
            login(page, app)
            page.evaluate("updateContextBudget(null); updateTokenGauge(8192, 32768)")
            gauge = page.locator("#token-gauge")
            expect(gauge).to_have_text("25%")
            expect(gauge).to_have_accessible_name("Context usage: 25%")
            gauge.tap()
            expect(page.locator("#budget-details")).to_be_visible()
            expect(page.locator("#budget-details")).to_contain_text("8,192")
            expect(page.locator("#budget-details")).to_contain_text("32,768")
            expect(page.locator("#budget-details")).to_contain_text("No measurement")
            page.evaluate("updateTokenGauge(8192, 32768, false, 0)")
            expect(page.locator("#budget-details")).to_contain_text("0% (0 / 8,192 tokens)")
            page.evaluate("updateTokenGauge(0, 32768, false, 0)")
            expect(page.locator("#budget-details")).to_contain_text("No measurement")
            gauge.tap()
            expect(page.locator("#budget-details")).to_be_hidden()
            page.evaluate("updateTokenGauge(32768, 32768)")
            expect(gauge).to_have_text("100%")
            page.evaluate("updateTokenGauge(0, 0)")
            expect(page.locator("#context-budget")).to_be_hidden()
    finally:
        context.close()


@pytest.mark.parametrize("language", ["ja", "en"])
def test_normal_chat_continues_above_tool_cutoff_in_browser(tmp_path, browser_page, language):
    from playwright.sync_api import expect

    page = browser_page
    with running_app(tmp_path / "app", mode="budget", model="fixture:cloud") as app:
        config = app.client.get("/api/settings").json()
        config["ui"]["language"] = language
        config["tools"]["context_usage_limit"] = 0.01
        assert app.client.put("/api/settings", headers=app.headers, json=config).is_success
        page.set_viewport_size({"width": 390, "height": 800})
        login(page, app)
        for index, message in enumerate(("first normal question", "second normal question")):
            page.locator("#input").fill(message)
            page.locator("#send-btn").click()
            expect(page.locator(".message.assistant .body")).to_have_text(["done"] * (index + 1))
            expect(page.locator("#cancel-btn")).to_be_disabled()
        expect(page.locator(".message.assistant .body")).to_have_text(["done", "done"])
        expect(page.locator(".warning-msg")).to_have_count(0)
        assert len(app.requests) == 2
        assert all(not request.get("tools") for request in app.requests)
        sessions = app.client.get("/api/sessions").json()["sessions"]
        saved = app.client.get(f"/api/sessions/{sessions[0]['id']}").json()
        assert [m["content"] for m in saved["messages"] if m["role"] == "assistant"] == [
            "done",
            "done",
        ]
        page.locator("#token-gauge").click()
        label = "ツール取得の停止ライン" if language == "ja" else "Tool retrieval cutoff"
        expect(page.locator("#budget-details")).to_contain_text(label + ": 1%")


@pytest.mark.parametrize(
    "mode,mcp",
    [
        ("llm", None),
        ("stream", None),
        ("mcp", "list"),
        ("mcp", "call"),
        ("empty", None),
        ("mcp", "http-call"),
    ],
)
def test_stop_button_reaps_worker_and_discards_late_output(tmp_path, browser_page, mode, mcp):
    page = browser_page
    with running_app(tmp_path / "app", mode=mode, mcp=mcp) as app:
        login(page, app)
        page.locator("#input").fill("research")
        page.locator("#send-btn").click()
        pid = wait_for(lambda: app.worker_pids() and app.worker_pids()[-1])
        descendants = []
        if mcp:
            stage = mcp.removeprefix("http-")
            events = wait_for(lambda: [e for e in app.mcp_events() if e["stage"] == stage])
            descendants = [] if mcp.startswith("http-") else [events[-1]["pid"]]
            if "child" in events[-1]:
                descendants.append(events[-1]["child"])
        else:
            assert app.entered.wait(20)
        if mode == "stream":
            page.get_by_text("partial", exact=True).wait_for()
        started = time.monotonic()
        page.locator("#cancel-btn").click()
        page.locator("#cancel-btn").dispatch_event("click")
        wait_for(lambda: all(not alive(p) for p in [pid, *descendants]), timeout=3)
        elapsed = time.monotonic() - started
        assert elapsed < 3
        print(f"stop mode={mode} mcp={mcp} elapsed={elapsed:.3f}s")
        app.release.set()
        if app.mcp_process:
            assert app.mcp_process.poll() is None
        page.locator("#send-btn").wait_for(state="visible")
        assert page.locator("#cancel-btn").is_disabled()
        assert "LATE" not in page.locator("#chat").inner_text()
        saved = app.client.get("/api/sessions").json()
        # The UI creates/selects its own session.
        session_id = saved[0]["id"] if isinstance(saved, list) else saved["sessions"][0]["id"]
        messages = app.client.get(f"/api/sessions/{session_id}").json()["messages"]
        if mode == "stream":
            assert messages[-1]["content"] == "partial"
        page.reload()
        assert "LATE" not in page.locator("#chat").inner_text()
        assert app.client.get(f"/api/sessions/{session_id}").json()["messages"] == messages
        app.mode = "normal"
        # Remove stalled listing for the next request.
        (app.directory / "mcpServers.json").write_text('{"mcpServers": {}}')
        page.locator("#input").fill("again")
        page.locator("#send-btn").click()
        page.get_by_text("done", exact=True).first.wait_for()


def test_closing_tab_and_switching_sessions_keep_job_running(tmp_path, browser_page):
    from playwright.sync_api import expect

    page = browser_page
    with running_app(tmp_path / "app", mode="stream") as app:
        other = app.client.post("/api/sessions", headers=app.headers).json()["id"]
        login(page, app)
        page.locator(f'[data-id="{app.session}"]').click()
        page.locator("#input").fill("research")
        page.locator("#send-btn").click()
        expect(page.locator("#chat")).to_contain_text("partial")
        pid = app.worker_pids()[-1]
        page.locator(f'[data-id="{other}"]').click()
        expect(page.locator("#send-btn")).to_be_enabled()
        expect(page.locator("#chat")).not_to_contain_text("partial")
        page.locator(f'[data-id="{app.session}"]').click()
        expect(page.locator("#chat")).to_contain_text("partial")
        expect(page.locator("#send-btn")).to_be_disabled()
        page.close()
        assert alive(pid)

        browser = page.context.browser
        assert browser is not None
        mobile = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True)
        try:
            reopened = mobile.new_page()
            login(reopened, app)
            reopened.locator("#menu-btn").click()
            reopened.locator(f'[data-id="{app.session}"]').click()
            expect(reopened.locator("#chat")).to_contain_text("partial")
            app.release.set()
            expect(reopened.locator("#chat")).to_contain_text("partialLATE")
            expect(reopened.locator("#send-btn")).to_be_enabled()
            assert "partialLATE" in app.client.get(f"/api/sessions/{app.session}").text
        finally:
            mobile.close()


@pytest.mark.parametrize("finish_race", [False, True])
def test_stop_and_immediate_resend(tmp_path, browser_page, finish_race):
    from playwright.sync_api import expect

    page = browser_page
    with running_app(tmp_path / "app", mode="stream") as app:
        login(page, app)
        page.locator("#input").fill("first request")
        page.locator("#send-btn").click()
        page.get_by_text("partial", exact=True).wait_for()
        old_pid = app.worker_pids()[-1]
        if finish_race:
            app.release.set()
        page.locator("#cancel-btn").dispatch_event("click")
        expect(page.locator("#send-btn")).to_be_enabled()
        # Resend without waiting for server-side process cleanup.
        app.mode = "normal"
        page.locator("#input").fill("second request")
        page.locator("#send-btn").click()
        page.get_by_text("done", exact=True).first.wait_for()
        expect(page.locator("#send-btn")).to_be_enabled()
        wait_for(lambda: not alive(old_pid), timeout=3)
        app.release.set()
        sessions = app.client.get("/api/sessions").json()["sessions"]
        session = app.client.get(f"/api/sessions/{sessions[0]['id']}").json()
        assert [m["content"] for m in session["messages"] if m["role"] == "user"] == [
            "first request",
            "second request",
        ]
        answers = [m["content"] for m in session["messages"] if m["role"] == "assistant"]
        assert len(answers) == 2
        assert answers[0] in {"partial", "partialLATE"}
        assert answers[1] == "done"
        assert app.requests[-1]["messages"][2] == {"role": "assistant", "content": answers[0]}


@pytest.mark.skipif(not os.environ.get("OLLAMA_WEB_LIVE_MODEL"), reason="Set live model explicitly")
def test_live_ollama_stop_and_resend(tmp_path, browser_page):
    from playwright.sync_api import expect

    model = os.environ["OLLAMA_WEB_LIVE_MODEL"]
    with running_app(tmp_path / "live", real_host="http://127.0.0.1:11434", model=model) as app:
        (app.directory / "settings.json").write_text(
            '{"ollama":{"options":{"num_predict":64,"num_ctx":4096,"temperature":0.0}}}',
            encoding="utf-8",
        )
        page = browser_page
        login(page, app)
        page.locator("#model-select").select_option(model)
        page.locator("#input").fill("Without using tools, list 1000 computing facts.")
        page.locator("#send-btn").click()
        pid = wait_for(lambda: app.worker_pids() and app.worker_pids()[-1])
        expect(page.locator(".message.assistant .body").last).to_contain_text(
            re.compile("[A-Za-z0-9]"),
            timeout=120000,
        )
        page.locator("#cancel-btn").click()
        wait_for(lambda: not alive(pid), timeout=3)
        page.locator("#input").fill("Reply with only OK.")
        page.locator("#send-btn").click()
        expect(page.locator("#cancel-btn")).to_be_disabled(timeout=120000)
        assert "OK" in page.locator("#chat").inner_text()


@pytest.mark.skipif(not os.environ.get("OLLAMA_WEB_LIVE_MODEL"), reason="Set live model explicitly")
def test_live_ollama_stdio_stop_and_resend(tmp_path, browser_page):
    from playwright.sync_api import expect

    model = os.environ["OLLAMA_WEB_LIVE_MODEL"]
    with running_app(
        tmp_path / "live-mcp",
        real_host="http://127.0.0.1:11434",
        model=model,
        mcp="call",
    ) as app:
        (app.directory / "settings.json").write_text(
            '{"ollama":{"options":{"num_predict":256,"num_ctx":4096,"temperature":0.0}}}',
            encoding="utf-8",
        )
        page = browser_page
        login(page, app)
        page.locator("#model-select").select_option(model)
        page.locator("#input").fill(
            "Call mcp__fixture__lookup once to look up information, then report its result."
        )
        page.locator("#send-btn").click()
        event = wait_for(
            lambda: next((e for e in app.mcp_events() if e["stage"] == "call"), None),
            timeout=120,
        )
        pid = app.worker_pids()[-1]
        started = time.monotonic()
        page.locator("#cancel-btn").click()
        wait_for(lambda: all(not alive(p) for p in [pid, event["pid"], event["child"]]), timeout=3)
        print(f"live stdio stop elapsed={time.monotonic() - started:.3f}s")
        (app.directory / "mcpServers.json").write_text('{"mcpServers": {}}')
        page.locator("#input").fill("Reply with only OK. Do not use tools.")
        page.locator("#send-btn").click()
        expect(page.locator("#cancel-btn")).to_be_disabled(timeout=120000)
        assert "OK" in page.locator("#chat").inner_text()
