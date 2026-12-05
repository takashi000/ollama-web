"""Real Chromium checks using the app's authenticated HTTP server and CSP."""

import pytest

from tests.support.chat_harness import running_app
from tests.test_chat_ui import browser_page as _browser_page
from tests.test_chat_ui import login

browser_page = _browser_page

pytestmark = pytest.mark.ui


def test_mathlive_pilot(tmp_path, browser_page):
    page = browser_page
    with running_app(tmp_path / "pilot", mode="normal") as app:
        login(page, app)
        violations, requests = [], []
        page.on("request", lambda r: requests.append(r.url))
        page.expose_function("reportCSP", lambda e: violations.append(e))
        page.evaluate(
            "document.addEventListener('securitypolicyviolation', "
            "e => window.reportCSP(e.violatedDirective))"
        )
        page.evaluate("""() => {
          window.mf = configureMathLive();
          document.body.append(mf);
          mf.value = '\\\\frac{1}{2}+\\\\sqrt{x}';
          mf.focus();
          mathVirtualKeyboard.layouts = [
            {label: 'Math', rows: [['1','2','3','+'], ['x','y','-','=']]}];
          mathVirtualKeyboard.show();
        }""")
        page.wait_for_function("document.fonts.status === 'loaded'")
        assert page.evaluate("mf.value") == r"\frac{1}{2}+\sqrt{x}"
        assert page.evaluate("mathVirtualKeyboard.visible")
        examples = [
            r"\frac{1}{2}",
            "x^{2}",
            "a_{i}",
            r"\sqrt{x}",
            r"\alpha+\pi",
            r"\int_{0}^{1}x dx",
            r"\sum_{i=1}^{n}i",
            "(x+1)",
        ]
        for latex in examples:
            assert (
                page.evaluate("s => MathPolicy.render(s, document.createElement('div'))", latex)
                is None
            )
        page.wait_for_timeout(300)
        assert not violations
        assert all(url.startswith(app.url + "/") for url in requests)


def set_formula(page, latex):
    page.locator("#math-field").evaluate(
        "(el, s) => { el.value = s; el.dispatchEvent(new Event('input')); }", latex
    )


def test_editor_insert_cancel_and_send(tmp_path, browser_page):
    from playwright.sync_api import expect

    page = browser_page
    with running_app(tmp_path / "editor", mode="normal") as app:
        login(page, app)
        text = page.locator("#input")
        text.fill("before replace after")
        text.evaluate("el => el.setSelectionRange(7, 14)")
        page.locator("#math-editor-btn").click()
        expect(page.locator("#math-editor-dialog")).to_be_visible()
        set_formula(page, r"\frac{1}{2}")
        expect(page.locator("#math-editor-insert")).to_be_enabled()
        page.locator("#math-keyboard-toggle").click()
        assert page.evaluate("mathVirtualKeyboard.visible")
        page.locator("#math-editor-insert").click()
        expect(text).to_have_value(r"before $\frac{1}{2}$ after")
        expect(text).to_be_focused()
        text.press("a")
        expect(text).to_have_value(r"before $\frac{1}{2}$a after")
        page.locator("#math-editor-btn").click()
        page.locator("#math-field").press("x")
        page.locator("#math-field").press("Enter")
        expect(page.locator(".message.user")).to_have_count(0)
        page.keyboard.press("Escape")
        expect(page.locator("#math-editor-btn")).to_be_focused()
        expect(text).to_have_value(r"before $\frac{1}{2}$a after")
        page.locator("#send-btn").click()
        expect(page.locator(".message.user .katex")).to_have_count(1)
        expect(page.locator(".message.assistant .body")).to_have_text("done")
        sessions = app.client.get("/api/sessions").json()["sessions"]
        session = app.client.get(f"/api/sessions/{sessions[0]['id']}").json()
        assert session["messages"][0]["content"] == r"before $\frac{1}{2}$a after"
        page.reload()
        page.evaluate("id => selectSession(id)", session["id"])
        expect(page.locator(".message.user .katex")).to_have_count(1)


@pytest.mark.parametrize("language", ["ja", "en"])
def test_layout_keyboard_and_focus(tmp_path, browser_page, language):
    from playwright.sync_api import expect

    page = browser_page
    with running_app(tmp_path / "layout", mode="normal") as app:
        config = app.client.get("/api/settings").json()
        config["ui"]["language"] = language
        app.client.put("/api/settings", headers=app.headers, json=config).raise_for_status()
        login(page, app)
        for width in [320, 390, 768, 1280]:
            page.set_viewport_size({"width": width, "height": 900})
            page.locator("#math-editor-btn").click()
            expect(page.locator("#math-editor-insert")).to_be_disabled()
            page.locator("#math-keyboard-toggle").click()
            keys = page.locator("#math-keyboard-container .MLK__keycap:visible")
            keys.filter(has_text="7").first.click()
            expect(page.locator("#math-editor-insert")).to_be_enabled()
            assert page.locator("#math-field").evaluate("e => e.value") == "7"
            for box in keys.evaluate_all(
                "els => els.map(e => ({width:e.getBoundingClientRect().width,"
                "height:e.getBoundingClientRect().height}))"
            ):
                assert box["width"] >= 44
                assert box["height"] >= 44
            row = [
                page.locator(s).bounding_box()
                for s in [".attach-btn", "#math-editor-btn", "#input", "#send-btn", "#cancel-btn"]
            ]
            assert all(
                a["x"] + a["width"] <= b["x"] + 1 for a, b in zip(row, row[1:], strict=False)
            )
            for _ in range(12):
                page.keyboard.press("Tab")
                assert page.evaluate(
                    "document.querySelector('#math-editor-dialog').contains(document.activeElement)"
                )
            set_formula(page, "+".join(["x"] * 200))
            expect(page.locator("#math-editor-insert")).to_be_enabled()
            for selector in [
                "#math-editor-dialog",
                "#math-editor-insert",
                "#math-editor-cancel",
                "#math-keyboard-toggle",
                "#math-keyboard-container",
            ]:
                box = page.locator(selector).bounding_box()
                assert box["x"] >= 0, (width, selector, box)
                assert box["x"] + box["width"] <= width + 1, (width, selector, box)
                assert box["y"] >= 0
                assert box["y"] + box["height"] <= 901, (width, selector, box)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=str(tmp_path / f"math-{language}-{width}.png"))
            page.locator("#math-editor-cancel").click()
            expect(page.locator("#math-editor-btn")).to_be_focused()


def paste_formula(page, latex):
    page.locator("#math-field").evaluate(
        """(el, s) => {
      const data = new DataTransfer(); data.setData('text/plain', s);
      el.dispatchEvent(new ClipboardEvent('paste', {
        clipboardData: data, bubbles: true, composed: true, cancelable: true}));
    }""",
        latex,
    )


def test_security_limits_network_and_state(tmp_path, browser_page):
    from playwright.sync_api import expect

    page = browser_page
    with running_app(tmp_path / "security", mode="normal") as app:
        urls, failures, violations = [], [], []
        page.on("request", lambda r: urls.append(r.url))
        page.on("requestfailed", lambda r: failures.append(r.url))
        page.expose_function("recordViolation", lambda x: violations.append(x))
        page.add_init_script(
            "document.addEventListener('securitypolicyviolation', "
            "e => window.recordViolation({directive:e.violatedDirective,"
            "source:e.sourceFile,line:e.lineNumber,sample:e.sample}))"
        )
        page.route(
            "**/*",
            lambda r: r.continue_() if r.request.url.startswith(app.url + "/") else r.abort(),
        )
        login(page, app)
        page.locator("#input").fill("keep draft")
        page.locator("#math-editor-btn").click()
        page.locator("#math-keyboard-toggle").click()
        bad = [
            r"\href{javascript:alert(1)}{x}",
            r"\htmlData{a=x}{y}",
            r"\includegraphics{https://evil.example/a}",
            r"\def\a{\a}\a",
            r'\enclose{box"><img src=x onerror=alert(1)>}{x}',
            '<img src="https://evil.example/a" onerror="alert(1)">',
            r"\rule{999999em}{999999em}",
            r"\unknown{x}",
            "x" * 2049,
            "{" * 33 + "x" + "}" * 33,
            r"\frac{1}{",
        ]
        for latex in bad:
            paste_formula(page, latex)
            expect(page.locator("#math-editor-status")).not_to_be_empty()
            assert page.locator("#math-field").evaluate("e => e.value") == ""
            assert page.evaluate("s => MathPolicy.render(s, document.createElement('div'))", latex)
        for size, error in [(2047, None), (2048, None), (2049, "limit")]:
            assert page.evaluate("s => MathPolicy.check('x'.repeat(s))", size) == error
        for depth, error in [(31, None), (32, None), (33, "limit")]:
            assert (
                page.evaluate("n => MathPolicy.check('{'.repeat(n)+'x'+'}'.repeat(n))", depth)
                == error
            )
        assert (
            page.evaluate(
                "MathfieldElement.createHTML('<img src=x onerror=alert(1)>"
                "<a href=javascript:alert(1)>x</a>')"
            )
            == ""
        )
        paste_formula(page, r"\sqrt{x}")
        expect(page.locator("#math-editor-insert")).to_be_enabled()
        page.locator("#math-display").select_option("block")
        page.locator("#math-editor-insert").click()
        expect(page.locator("#input")).to_have_value("keep draft\n$$\\sqrt{x}$$")
        # Cancellation on a programmatic session change must also discard the selection snapshot.
        page.locator("#math-editor-btn").click()
        page.evaluate("() => createSession()")
        expect(page.locator("#math-editor-dialog")).not_to_be_visible()
        assert not violations
        assert not failures
        assert all(url.startswith(app.url + "/") for url in urls)


@pytest.mark.parametrize(
    "asset",
    [
        "mathlive.min.js",
        "purify.min.js",
        "katex.min.js",
        "/fonts/",
        "math-editor.js",
        "mathlive-config.js",
        "math-policy.js",
        "math-keyboard.js",
    ],
)
def test_failed_assets_keep_chat_available(tmp_path, browser_page, asset):
    from playwright.sync_api import expect

    page = browser_page
    with running_app(tmp_path / "failed", mode="normal") as app:
        urls = []
        page.on("request", lambda r: urls.append(r.url))
        page.route("**/*", lambda r: r.abort() if asset in r.request.url else r.continue_())
        login(page, app)
        page.locator("#input").fill("draft survives")
        if asset == "math-editor.js":
            expect(page.locator("#math-editor-btn")).to_be_disabled()
            expect(page.locator("#math-editor-load-status")).to_contain_text("unavailable")
            page.locator("#send-btn").click()
            expect(page.locator(".message.assistant .body")).to_have_text("done")
            assert all(url.startswith(app.url + "/") for url in urls)
            return
        page.locator("#math-editor-btn").click()
        if asset == "katex.min.js":
            set_formula(page, "x+1")
        elif asset == "/fonts/":
            set_formula(page, r"\frac{1}{2}+\alpha")
        expect(page.locator("#math-editor-insert")).to_be_disabled()
        expect(page.locator("#math-editor-status")).to_contain_text("unavailable")
        page.locator("#math-editor-cancel").click()
        expect(page.locator("#input")).to_have_value("draft survives")
        page.locator("#send-btn").click()
        expect(page.locator(".message.assistant .body")).to_have_text("done")
        assert all(url.startswith(app.url + "/") for url in urls)


def test_common_rendering_copy_and_persistence(tmp_path, browser_page):
    from playwright.sync_api import expect

    page = browser_page
    with running_app(tmp_path / "rendering", mode="normal") as app:
        app.response = r"Answer $\sqrt{x}$ and $\href{https://evil.example/}{x}$"
        login(page, app)
        page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=app.url)
        page.evaluate("""() => {
          const original = katex.render;
          window.renderOptions = [];
          katex.render = (s, el, options) => {
            renderOptions.push(options);
            return original(s, el, options);
          };
        }""")
        page.locator("#math-editor-btn").click()
        set_formula(page, "x^{2}")
        expect(page.locator("#math-preview .katex")).to_have_count(1)
        page.locator("#math-editor-insert").click()
        raw = page.locator("#input").input_value()
        page.locator("#send-btn").click()
        expect(page.locator(".message.user .katex")).to_have_count(1)
        expect(page.locator("#cancel-btn")).to_be_disabled()
        expect(page.locator(".message.assistant .katex")).to_have_count(1)
        assert (
            page.locator(".message.assistant .math-inline").last.inner_text().startswith(r"\href")
        )
        expect(page.locator(".message.assistant a")).to_have_count(0)
        page.locator(".message.user .copy-btn").click()
        assert page.evaluate("navigator.clipboard.readText()") == raw
        sessions = app.client.get("/api/sessions").json()["sessions"]
        session = app.client.get(f"/api/sessions/{sessions[0]['id']}").json()
        assert session["messages"][0]["content"] == raw
        assert session["messages"][-1]["content"] == app.response
        page.evaluate("id => selectSession(id)", session["id"])
        expect(page.locator(".message.user .katex")).to_have_count(1)
        expect(page.locator(".message.assistant .katex")).to_have_count(1)
        assert page.evaluate("""renderOptions.length >= 5 && renderOptions.every(o =>
          o.trust === false && o.maxSize === 10 && o.maxExpand === 200 &&
          o.throwOnError === true && Object.getPrototypeOf(o.macros) === null)""")
        assert page.evaluate(
            "new Set(renderOptions.map(o => o.macros)).size === renderOptions.length"
        )


def test_touch_emulation_cursor_and_templates(tmp_path, browser_page):
    """Chromium touch emulation is separate from G7 physical-device checks."""
    from playwright.sync_api import expect

    with running_app(tmp_path / "touch", mode="normal") as app:
        context = browser_page.context.browser.new_context(
            has_touch=True, is_mobile=True, viewport={"width": 390, "height": 844}
        )
        page = context.new_page()
        login(page, app)
        page.locator("#input").fill("AB")
        page.locator("#input").evaluate("e => e.setSelectionRange(1,1)")
        page.locator("#math-editor-btn").tap()
        expect(page.locator("#math-editor-insert")).to_be_disabled()
        assert page.evaluate("mathVirtualKeyboard.visible")
        keys = page.locator("#math-keyboard-container .MLK__keycap:visible")
        keys.filter(has_text="7").first.tap()
        keys.filter(has_text="a/b").first.tap()
        keys.filter(has_text="2").first.tap()
        expect(page.locator("#math-editor-insert")).to_be_enabled()
        page.locator("#math-editor-insert").tap()
        assert page.locator("#input").input_value() == r"A$\frac72$B"
        assert page.locator("#input").evaluate("e => e.selectionStart") == 10
        page.locator("#math-editor-btn").tap()
        # Physical editing must really change the value, including cursor/delete.
        page.keyboard.type("x+12")
        page.keyboard.press("Backspace")
        expect(page.locator("#math-editor-insert")).to_be_enabled()
        assert page.locator("#math-field").evaluate("e => e.value") == "x+1"
        keys.filter(has_text="←").first.tap()
        keys.filter(has_text="7").first.tap()
        assert page.locator("#math-field").evaluate("e => e.value") == "x+71"
        keys.filter(has_text="⌫").first.tap()
        assert page.locator("#math-field").evaluate("e => e.value") == "x+1"
        page.locator("#math-editor-cancel").tap()
        context.close()


def test_all_keyboard_symbols_roundtrip(tmp_path, browser_page):
    """Every offered key must survive MathLive serialization and safe KaTeX rendering."""
    page = browser_page
    with running_app(tmp_path / "symbols", mode="normal") as app:
        login(page, app)
        page.locator("#math-editor-btn").click()
        results = page.evaluate(r"""() => {
          const field = document.querySelector('#math-field');
          const errors = [];
          let count = 0;
          for (const category of MathKeyboard.categories) {
            for (const key of category.keys) {
              count++;
              const sample = key.insert.replace(/#(?:0|@|\?)/g, 'x');
              const rawError = MathPolicy.render(sample, document.createElement('div'));
              field.value = sample;
              const value = field.getValue('latex');
              const outputError = MathPolicy.render(value, document.createElement('div'));
              if (rawError || outputError || field.errors.length) {
                errors.push({category:category.id,label:key.label,sample,value,
                  rawError,outputError,parseErrors:field.errors});
              }
            }
          }
          return {count,errors};
        }""")
        assert results["count"] >= 300
        import json

        assert not results["errors"], json.dumps(results["errors"], ensure_ascii=True)


@pytest.mark.parametrize("language", ["ja", "en"])
def test_category_layouts_and_safe_input(tmp_path, browser_page, language):
    from playwright.sync_api import expect

    page = browser_page
    with running_app(tmp_path / "categories", mode="normal") as app:
        config = app.client.get("/api/settings").json()
        config["ui"]["language"] = language
        app.client.put("/api/settings", headers=app.headers, json=config).raise_for_status()
        urls, violations, failures = [], [], []
        page.on("request", lambda r: urls.append(r.url))
        page.on("requestfailed", lambda r: failures.append(r.url))
        page.expose_function("captureCSP", lambda v: violations.append(v))
        page.add_init_script(
            "document.addEventListener('securitypolicyviolation', "
            "e => window.captureCSP(e.violatedDirective))"
        )
        page.route(
            "**/*",
            lambda r: r.continue_() if r.request.url.startswith(app.url + "/") else r.abort(),
        )
        login(page, app)
        page.locator("#math-editor-btn").click()
        category = page.locator("#math-keyboard-category")
        ids = category.locator("option").evaluate_all("els => els.map(e => e.value)")
        assert len(ids) == 13
        assert page.evaluate("MathfieldElement.locale") == language
        for width in [320, 390, 768, 1280]:
            page.set_viewport_size({"width": width, "height": 900})
            set_formula(page, "a+b")
            page.locator("#math-field").evaluate("e => { e.position = 1; }")
            for name in ids:
                category.select_option(name)
                assert page.locator("#math-field").evaluate("e => e.value") == "a+b"
                assert page.locator("#math-field").evaluate("e => e.position") == 1
                expect(page.locator("#math-editor-insert")).to_be_enabled()
                expected = page.evaluate(
                    "id => MathKeyboard.categories.find(c => c.id === id).keys.length + 6", name
                )
                expect(page.locator("#math-keyboard-container .MLK__keycap:visible")).to_have_count(
                    expected
                )
                bounds = page.locator("#math-keyboard-container .MLK__keycap:visible").evaluate_all(
                    "els => els.map(e => {const r=e.getBoundingClientRect();"
                    "return {x:r.x,y:r.y,width:r.width,height:r.height}})"
                )
                assert bounds
                for box in bounds:
                    assert box["width"] >= 44, (name, width, box)
                    assert box["height"] >= 44, (name, width, box)
                    assert box["x"] >= 0 and box["x"] + box["width"] <= width + 1
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                if name in ["basic", "lowercase", "greek", "functions"]:
                    page.screenshot(path=str(tmp_path / f"{language}-{width}-{name}.png"))
        for latex in [
            "x<a",
            "a>b",
            "x<y>z",
            r"10\%",
            r"\{x\}",
            r"\binom{n}{k}",
            r"\forall x\in\mathbb{R}",
        ]:
            assert (
                page.evaluate("s => MathPolicy.render(s,document.createElement('div'))", latex)
                is None
            )
        for latex in [
            r"\href{https://evil.example}{x}",
            r"\htmlStyle{color:red}{x}",
            r"\def\a{\a}\a",
            r"\includegraphics{https://evil.example/x}",
            "<img src=https://evil.example/x onerror=alert(1)>",
            r"\begin{matrix}a&b\end{matrix}",
            "10%comment",
            "x" * 2049,
        ]:
            assert page.evaluate("s => MathPolicy.check(s)", latex)
        assert not failures
        assert not violations
        assert all(url.startswith(app.url + "/") for url in urls)


def test_touch_letters_symbols_and_template_navigation(tmp_path, browser_page):
    """Build a complete formula with touch keys, without an OS keyboard."""
    from playwright.sync_api import expect

    with running_app(tmp_path / "touch-categories", mode="normal") as app:
        context = browser_page.context.browser.new_context(
            has_touch=True, is_mobile=True, viewport={"width": 390, "height": 844}
        )
        try:
            page = context.new_page()
            login(page, app)
            page.locator("#input").fill("before after")
            page.locator("#input").evaluate("e => e.setSelectionRange(7,7)")
            page.locator("#math-editor-btn").tap()
            category = page.locator("#math-keyboard-category")
            field = page.locator("#math-field")
            keys = page.locator("#math-keyboard-container .MLK__keycap:visible")
            keyboard = page.locator("#math-keyboard-container .ML__keyboard")
            first_keyboard = keyboard.element_handle()
            assert keyboard.evaluate("""element => {
              const ids = [...element.querySelectorAll(".MLK__keycap")].map(key => key.id);
              return ids.length === new Set(ids).size;
            }""")

            def tap(group, label):
                if group in ["basic", "lowercase", "uppercase", "greek"]:
                    page.locator(f'#math-keyboard-shortcuts [data-category="{group}"]').tap()
                else:
                    category.select_option(group)
                keys.filter(has=page.get_by_text(label, exact=True)).first.tap()

            # Letters at the beginning, middle and end of both alphabet pages.
            for letter in "afmz":
                tap("lowercase", letter)
            for letter in "AFMZ":
                tap("uppercase", letter)
            assert keyboard.evaluate("(element, original) => element === original", first_keyboard)
            expect(field).to_have_js_property("value", "afmzAFMZ")
            page.locator("#math-editor-cancel").tap()
            page.locator("#math-editor-btn").tap()
            tap("lowercase", "a")
            tap("basic", "+")
            tap("uppercase", "B")
            tap("basic", "≤")
            tap("basic", "1")
            tap("basic", "0")
            tap("relations", "%")
            expect(page.locator("#math-editor-insert")).to_be_enabled()
            original = field.evaluate("e => e.value")
            tap("greek", "↶")
            expect(field).not_to_have_js_property("value", original)
            tap("uppercase", "↷")
            expect(field).to_have_js_property("value", original)
            page.locator("#math-editor-insert").tap()
            value = page.locator("#input").input_value()
            assert value.startswith("before $a+B") and value.endswith("$after")
            assert r"\%" in value
            page.locator("#send-btn").tap()
            expect(page.locator(".message.user .katex")).to_have_count(1)
            expect(page.locator("#cancel-btn")).to_be_disabled()
            page.locator("#math-editor-btn").tap()
            tap("statistics", "P(A|B)")
            tap("uppercase", "A")
            tap("uppercase", "⇥")
            tap("uppercase", "B")
            expect(page.locator("#math-editor-insert")).to_be_enabled()
            latex = field.evaluate("e => e.value")
            assert "A" in latex and "B" in latex and r"\mid" in latex
            page.locator("#math-editor-cancel").tap()
        finally:
            context.close()
