"use strict";
(() => {
  const button = document.getElementById("math-editor-btn");
  const dialog = document.getElementById("math-editor-dialog");
  const input = document.getElementById("input");
  const status = document.getElementById("math-editor-status");
  const preview = document.getElementById("math-preview");
  const insert = document.getElementById("math-editor-insert");
  const display = document.getElementById("math-display");
  const keyboardButton = document.getElementById("math-keyboard-toggle");
  const categorySelect = document.getElementById("math-keyboard-category");
  let field, snapshot, timer, failure = false;
  function updateKeyboardShortcuts() {
    for (const shortcut of document.querySelectorAll("#math-keyboard-shortcuts button")) {
      shortcut.setAttribute("aria-pressed", String(shortcut.dataset.category === categorySelect.value));
    }
  }
  function showKeyboard() {
    const kb = window.mathVirtualKeyboard;
    kb.executeCommand(["switchKeyboardLayer", `math-keys-${categorySelect.value}`]);
    keyboardButton.setAttribute("aria-pressed", String(kb.visible));
  }
  function focusField() {
    field.focus();
    // MathLive 0.111.4 can retain its internal focus flag across native dialog
    // focus changes. Focus its editable sink as well (covered by browser tests).
    field.shadowRoot?.querySelector('[part="keyboard-sink"]')?.focus({ preventScroll: true });
  }
  const errorText = (code) => t(`math.error_${code}`);
  function report(code) {
    status.textContent = code ? errorText(code) : "";
    insert.disabled = !!code;
  }
  function refresh() {
    clearTimeout(timer);
    if (!field || failure) return report("unavailable");
    const latex = field.getValue("latex");
    const error = MathPolicy.render(latex, preview, display.value === "block");
    report(field.errors?.length ? "invalid" : error);
  }
  function close(focus = true) {
    clearTimeout(timer);
    window.mathVirtualKeyboard?.hide();
    keyboardButton.setAttribute("aria-pressed", "false");
    if (dialog.open) dialog.close();
    snapshot = null;
    if (field) field.value = "";
    preview.textContent = "";
    if (focus) button.focus();
  }
  document.addEventListener("chat-session-change", () => { if (dialog.open) close(); });
  dialog.addEventListener("cancel", (e) => { e.preventDefault(); close(); });
  document.addEventListener("keydown", (e) => {
    if (dialog.open && e.key === "Escape") {
      e.preventDefault();
      e.stopImmediatePropagation();
      close();
    }
    if (dialog.open && e.key === "Tab") {
      e.preventDefault();
      e.stopImmediatePropagation();
      const controls = [...dialog.querySelectorAll("math-field, select:not(:disabled), button:not(:disabled)")];
      const index = controls.indexOf(document.activeElement);
      const target = controls[(index + (e.shiftKey ? -1 : 1) + controls.length) % controls.length];
      if (target === field) focusField();
      else target?.focus();
    }
  }, true);
  document.getElementById("math-editor-cancel").addEventListener("click", () => close());
  dialog.addEventListener("keydown", (e) => {
    // Native dialog confines focus, including the keyboard mounted inside it.
    if (e.key === "Enter") e.stopPropagation();
  });
  function keyboard() {
    const kb = window.mathVirtualKeyboard;
    kb.container = document.getElementById("math-keyboard-container");
    kb.editToolbar = "none";
    // MathLive 0.111.4 uses time and randomness here. With all layers registered,
    // a duplicate ID can make one key display and execute another key's command.
    let nextKeyId = 0;
    kb.registerKeycap = function (keycap) {
      const id = `ML__k-ollama-${++nextKeyId}`;
      this.keycapRegistry[id] = keycap;
      return id;
    };
    // Changing layouts schedules a DOM rebuild that can interrupt a tap.
    const layers = MathKeyboard.categories.map((category) => {
      const rows = [];
      for (let index = 0; index < category.keys.length; index += 6) rows.push(category.keys.slice(index, index + 6));
      rows.push([
        { label: "←", tooltip: t("math.previous"), command: "moveToPreviousChar" },
        { label: "→", tooltip: t("math.next"), command: "moveToNextChar" },
        { label: "⌫", tooltip: t("math.delete"), command: "deleteBackward" },
        { label: "⇥", tooltip: t("math.next_slot"), command: "moveToNextPlaceholder" },
        { label: "↶", tooltip: t("math.undo"), command: "undo" },
        { label: "↷", tooltip: t("math.redo"), command: "redo" },
      ]);
      return { id: `math-keys-${category.id}`, rows };
    });
    kb.layouts = [{ displayEditToolbar: false, layers }];
    for (const category of MathKeyboard.categories) {
      const option = document.createElement("option");
      option.value = category.id;
      option.textContent = t(`math.categories.${category.id}`);
      categorySelect.append(option);
    }
    for (const [id, label] of [["basic", "123"], ["lowercase", "abc"], ["uppercase", "ABC"], ["greek", "αβ"]]) {
      const shortcut = document.createElement("button");
      shortcut.type = "button";
      shortcut.textContent = label;
      shortcut.dataset.category = id;
      shortcut.setAttribute("aria-label", t(`math.categories.${id}`));
      // Keep the mathfield connected while tapping a category shortcut.
      shortcut.addEventListener("pointerdown", (event) => event.preventDefault());
      shortcut.addEventListener("click", () => {
        if (categorySelect.value === id && kb.visible) {
          focusField();
          return;
        }
        categorySelect.value = id;
        categorySelect.dispatchEvent(new Event("change"));
      });
      document.getElementById("math-keyboard-shortcuts").append(shortcut);
    }
    categorySelect.disabled = false;
    categorySelect.addEventListener("change", () => {
      updateKeyboardShortcuts();
      focusField();
      showKeyboard();
    });
    kb.addEventListener("virtual-keyboard-toggle", () => {
      keyboardButton.setAttribute("aria-pressed", String(kb.visible));
    });
  }
  function initialize() {
    if (!window.MathKeyboard) throw new Error("math keyboard unavailable");
    field = configureMathLive();
    field.id = "math-field";
    field.setAttribute("aria-label", t("math.field"));
    field.setAttribute("aria-describedby", "math-editor-help");
    // Only validated plain LaTeX reaches MathLive's parser via clipboard/drop.
    field.addEventListener("paste", (e) => {
      e.preventDefault();
      e.stopImmediatePropagation();
      const latex = e.clipboardData?.getData("text/plain") || "";
      const error = MathPolicy.check(latex);
      if (error || field.value.length + latex.length > MathPolicy.maxLength) {
        return report(error || "limit");
      }
      const test = document.createElement("div");
      const invalid = MathPolicy.render(latex, test);
      if (invalid) return report(invalid);
      field.insert(latex, { format: "latex" });
      refresh();
    }, true);
    field.addEventListener("drop", (e) => { e.preventDefault(); e.stopImmediatePropagation(); }, true);
    field.addEventListener("beforeinput", (e) => {
      if (e.inputType?.startsWith("delete") || e.inputType?.startsWith("history")) return;
      // MathLive sends trusted palette templates before substituting selection
      // and placeholders. Clipboard text has already passed the stricter gate.
      const code = e.data ? MathPolicy.check(e.data.replace(/#(?:0|@|\?)/g, "1").replace(/^%$/, "\\%")) : null;
      if (code === "unsupported" || code === "limit" || field.value.length + (e.data?.length || 1) > MathPolicy.maxLength) {
        e.preventDefault();
        report(code || "limit");
      }
    });
    field.addEventListener("input", () => {
      insert.disabled = true;
      clearTimeout(timer);
      timer = setTimeout(refresh, 120);
    });
    document.getElementById("math-field-host").append(field);
    field.addEventListener("pointerdown", () => requestAnimationFrame(focusField));
    keyboard();
  }
  button.addEventListener("click", () => {
    snapshot = { start: input.selectionStart, end: input.selectionEnd,
      value: input.value, session: currentSessionId };
    failure = false;
    display.value = "inline";
    dialog.showModal();
    try {
      if (!field) initialize();
      categorySelect.value = "basic";
      updateKeyboardShortcuts();
      field.value = "";
      refresh();
      focusField();
      if ([...document.fonts].some((f) => /KaTeX/.test(f.family) && f.status === "error")) {
        failure = true;
        report("unavailable");
      }
      if (matchMedia("(pointer: coarse)").matches) {
        showKeyboard();
      }
    } catch {
      failure = true;
      report("unavailable");
    }
  });
  keyboardButton.addEventListener("pointerdown", (event) => event.preventDefault());
  keyboardButton.addEventListener("click", () => {
    if (!field || failure) return;
    focusField();
    if (mathVirtualKeyboard.visible) mathVirtualKeyboard.hide();
    else showKeyboard();
    keyboardButton.setAttribute("aria-pressed", String(mathVirtualKeyboard.visible));
  });
  display.addEventListener("change", refresh);
  insert.addEventListener("click", () => {
    refresh();
    if (insert.disabled || !snapshot) return;
    if (currentSessionId !== snapshot.session || input.value !== snapshot.value) return close();
    const latex = field.getValue("latex");
    const before = input.value.slice(0, snapshot.start);
    const after = input.value.slice(snapshot.end);
    const text = display.value === "block"
      ? `${before && !before.endsWith("\n") ? "\n" : ""}$$${latex}$$${after && !after.startsWith("\n") ? "\n" : ""}`
      : `$${latex}$`;
    input.setRangeText(text, snapshot.start, snapshot.end, "end");
    close(false);
    input.focus();
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  // A missing font is a feature failure, never a reason to fetch elsewhere.
  document.fonts.addEventListener("loadingerror", (e) => {
    if (dialog.open && e.fontfaces.some((f) => /KaTeX/.test(f.family))) {
      failure = true;
      report("unavailable");
    }
  });
  button.disabled = false;
})();
