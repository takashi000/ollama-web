"""Real ASGI startup, HTTP and browser checks for the cleanup compatibility."""

import select
import socket
import sys

import pytest

from tests.support.chat_harness import running_app


def assert_no_callback_errors(directory):
    output = (directory / "app-output.log").read_text(encoding="utf-8", errors="replace")
    assert "Exception in callback" not in output
    if sys.platform == "win32" and sys.version_info[:2] == (3, 14):
        server_log = (directory / "server.log").read_text(encoding="utf-8")
        assert (
            "Installed Windows Proactor shutdown cleanup guard" in server_log
            or "Windows Proactor cleanup is already fixed upstream" in server_log
        )


def test_asgi_startup_and_half_closed_http_connections(tmp_path):
    directory = tmp_path / "app"
    with running_app(directory, mode="normal") as app:
        for _ in range(10):
            with socket.create_connection(("127.0.0.1", app.port), timeout=3) as peer:
                peer.sendall(b"GET /static/login.js HTTP/1.1\r\nHost: localhost\r\n\r\n")
                assert select.select([peer], [], [], 3)[0]
                peer.shutdown(socket.SHUT_WR)
            assert app.client.get("/api/auth/status").status_code == 200
        assert app.client.get("/static/login.js").status_code == 200
    assert_no_callback_errors(directory)


@pytest.mark.ui
def test_browser_early_and_loaded_tab_closures(tmp_path):
    from playwright.sync_api import sync_playwright

    directory = tmp_path / "app"
    with running_app(directory, mode="normal") as app, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            for authenticated in [False, True]:
                for until in ["commit", "load"]:
                    context = browser.new_context()
                    try:
                        if authenticated:
                            assert context.request.post(
                                app.url + "/api/auth/login", data={"pin": "123456"}
                            ).ok
                        for _ in range(5):
                            page = context.new_page()
                            page.goto(
                                app.url + ("/" if authenticated else "/login"), wait_until=until
                            )
                            page.close()
                    finally:
                        context.close()
                    assert app.client.get("/api/auth/status").status_code == 200
        finally:
            browser.close()
    assert_no_callback_errors(directory)
