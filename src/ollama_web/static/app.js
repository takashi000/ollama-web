"use strict";

const chatEl = document.getElementById("chat");
const formEl = document.getElementById("input-form");
const inputEl = document.getElementById("input");
const sendBtn = document.getElementById("send-btn");
const modelSelect = document.getElementById("model-select");
const thinkToggle = document.getElementById("think-toggle");
const clearBtn = document.getElementById("clear-btn");
const cancelBtn = document.getElementById("cancel-btn");
const fileInput = document.getElementById("file-input");
const attachmentsEl = document.getElementById("attachments");
const savedFilesEl = document.getElementById("saved-files");
const savedFileSelect = document.getElementById("saved-file-select");
const savedFileAttach = document.getElementById("saved-file-attach");
const savedFileDownload = document.getElementById("saved-file-download");
const savedFilePreview = document.getElementById("saved-file-preview");
const savedFilePreviewText = document.getElementById("saved-file-preview-text");
const sessionListEl = document.getElementById("session-list");
const newSessionBtn = document.getElementById("new-session-btn");
const menuBtn = document.getElementById("menu-btn");
const sidebar = document.getElementById("sidebar");
const sidebarBackdrop = document.getElementById("sidebar-backdrop");
const deleteSessionModal = document.getElementById("delete-session-modal");
const deleteSessionCancelBtn = document.getElementById("delete-session-cancel");
const deleteSessionConfirmBtn = document.getElementById("delete-session-confirm");
const deleteSessionStatus = document.getElementById("delete-session-status");
const TOOLS = window.TOOLS || [];

// This listener is installed before the optional editor scripts load.
window.addEventListener("error", (event) => {
  const source = event.target;
  if (source instanceof HTMLScriptElement && /(?:mathlive\.min|mathlive-config|math-editor|math-keyboard)\.js(?:\?|$)/.test(source.src)) {
    const status = document.getElementById("math-editor-load-status");
    status.textContent = t("math.error_unavailable");
    status.hidden = false;
  }
}, true);

let currentSessionId = null;
let currentSession = null;
let sessionSelectionRequest = 0;
let pendingFiles = [];
let abortController = null;
let currentCapabilities = new Set();
let stickToBottom = true;
let pendingDeleteSessionId = null;
let deleteSessionTrigger = null;

function updateThinkToggleState() {
  if (!thinkToggle) return;
  if (currentCapabilities.has("thinking")) {
    thinkToggle.disabled = false;
    thinkToggle.parentElement.classList.remove("disabled");
  } else {
    thinkToggle.disabled = true;
    thinkToggle.checked = false;
    thinkToggle.parentElement.classList.add("disabled");
  }
}

let capabilitiesRequest = 0;
let modelListRequest = 0;

async function loadModelCapabilities() {
  const request = ++capabilitiesRequest;
  const model = modelSelect.value;
  if (!model) {
    currentCapabilities = new Set();
    updateThinkToggleState();
    return;
  }
  try {
    const res = await fetch(`/api/models/${encodeURIComponent(model)}/capabilities`);
    if (!res.ok) throw new Error(res.statusText);
    const data = await res.json();
    if (request !== capabilitiesRequest) return;
    currentCapabilities = new Set((data.capabilities || []).map((c) => c.toLowerCase()));
  } catch (err) {
    if (request !== capabilitiesRequest) return;
    console.error("failed to load model capabilities", err);
    currentCapabilities = new Set();
  }
  updateThinkToggleState();
}

async function refreshModels() {
  const request = ++modelListRequest;
  ++capabilitiesRequest;
  currentCapabilities = new Set();
  updateThinkToggleState();
  const selected = modelSelect.value;
  modelSelect.disabled = true;
  try {
    const response = await csrfFetch("/api/models");
    if (request !== modelListRequest) return true;
    if (!response.ok) throw new Error(response.statusText);
    const { models } = await response.json();
    if (request !== modelListRequest) return true;
    modelSelect.replaceChildren(...models.map((model) => new Option(model, model)));
    if (models.includes(selected)) {
      modelSelect.value = selected;
    } else if (models.includes(modelSelect.dataset.defaultModel)) {
      modelSelect.value = modelSelect.dataset.defaultModel;
    }
    void loadModelCapabilities();
    return true;
  } catch {
    if (request === modelListRequest) modelSelect.replaceChildren();
    return request !== modelListRequest;
  } finally {
    if (request === modelListRequest) modelSelect.disabled = false;
  }
}

function getCookie(name) {
  const prefix = `${name}=`;
  for (const part of document.cookie.split(";")) {
    const trimmed = part.trim();
    if (trimmed.startsWith(prefix)) {
      return decodeURIComponent(trimmed.slice(prefix.length));
    }
  }
  return "";
}

function csrfHeaders(headers = {}) {
  const token = getCookie("ollama_web_csrf");
  return token ? { ...headers, "X-CSRF-Token": token } : headers;
}

async function csrfFetch(url, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = ["POST", "PUT", "PATCH", "DELETE"].includes(method)
    ? csrfHeaders(options.headers || {})
    : options.headers;
  const res = await fetch(url, { ...options, headers });
  if (res.status === 401) {
    window.location.assign(`/login?next=${encodeURIComponent(window.location.pathname)}`);
  }
  return res;
}

function simpleMarkdownToHtml(text) {
  const el = document.createElement("div");
  el.setAttribute("style", "white-space:pre-wrap");
  el.textContent = text;
  return el.outerHTML;
}

function protectMath(text) {
  const placeholders = [];
  const store = (display, latex) => {
    const id = `MATH_PLACEHOLDER_${placeholders.length}_`;
    placeholders.push({ id, display, latex });
    return id;
  };
  const processed = text
    .replace(/(?<!\$)\$\$([\s\S]+?)\$\$(?!\$)/g, (_, latex) => store(true, latex))
    .replace(/(?<!\$)\$((?:\\.|[^\\\n$])+?)\$(?!\$)/g, (_, latex) => store(false, latex))
    .replace(/(?<!\S)\\\[([\s\S]+?)\\\](?!\S)/g, (_, latex) => store(true, latex))
    .replace(/(?<!\S)\\\(((?:\\.|[^\\\n])+?)\\\)(?!\S)/g, (_, latex) => store(false, latex));
  return { text: processed, placeholders };
}

function escapeHtmlMath(latex) {
  return latex
    .replace(/&/g, String.fromCharCode(38, 97, 109, 112, 59))
    .replace(/</g, String.fromCharCode(38, 108, 116, 59))
    .replace(/>/g, String.fromCharCode(38, 103, 116, 59));
}

function restoreMath(html, placeholders) {
  let out = html;
  for (const { id, display, latex } of placeholders) {
    const tag = display ? "div" : "span";
    const cls = display ? "math-block" : "math-inline";
    out = out.split(id).join(`<${tag} class="${cls}">${escapeHtmlMath(latex)}</${tag}>`);
  }
  return out;
}

function renderMarkdown(text) {
  if (typeof marked !== "undefined" && marked.parse) {
    try {
      const { text: protectedText, placeholders } = protectMath(text);
      const html = marked.parse(protectedText);
      if (typeof html === "string") {
        const restored = restoreMath(html, placeholders);
        return typeof DOMPurify !== "undefined" && DOMPurify.sanitize
          ? DOMPurify.sanitize(restored)
          : simpleMarkdownToHtml(text);
      }
    } catch {
      // fall through
    }
  }
  return simpleMarkdownToHtml(text);
}

function renderMathIn(el) {
  window.MathPolicy?.renderAll(el);
}

function highlightIn(el) {
  if (typeof hljs !== "undefined" && hljs.highlightElement) {
    el.querySelectorAll("pre code").forEach((block) => {
      try {
        hljs.highlightElement(block);
      } catch {
        /* ignore */
      }
    });
  }
}

function addMessage(role, rawText, showCopy = false) {
  const div = document.createElement("div");
  div.className = `message ${role}`;
  div.dataset.rawText = rawText || "";
  const roleEl = document.createElement("div");
  roleEl.className = "role";
  roleEl.textContent = role === "user" ? t("roles.user") : t("roles.assistant");
  const body = document.createElement("div");
  body.className = "body";
  div.append(roleEl, body);
  let extras = null;
  if (role === "assistant") {
    extras = document.createElement("div");
    extras.className = "extras";
    div.appendChild(extras);
  }
  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "copy-btn";
  copyBtn.title = t("common.copy", "Copy");
  copyBtn.setAttribute("aria-label", t("common.copy", "Copy"));
  copyBtn.textContent = "📋";
  copyBtn.hidden = !showCopy;
  copyBtn.addEventListener("click", async () => {
    const raw = div.dataset.rawText || "";
    let feedback = "✓";

    try {
      if (!navigator.clipboard?.writeText) {
        throw new Error("Clipboard API is unavailable");
      }
      await navigator.clipboard.writeText(raw);
    } catch (err) {
      console.error("failed to copy message", err);
      feedback = "⚠";
    }

    copyBtn.textContent = feedback;
    setTimeout(() => {
      copyBtn.textContent = "📋";
    }, 1200);
  });
  div.appendChild(copyBtn);
  chatEl.appendChild(div);
  if (stickToBottom) {
    chatEl.scrollTop = chatEl.scrollHeight;
  }
  return { body, extras, div, copyBtn };
}

function addToolBubble(parentExtras, name, args) {
  const det = document.createElement("details");
  det.className = "tool";
  const label = typeof window.toolLabel === "function" ? window.toolLabel(name) : name;
  const sum = document.createElement("summary");
  sum.textContent = t("status.executing_tool", "Executing {label}…").replace("{label}", label);
  det.appendChild(sum);
  if (args && Object.keys(args).length) {
    const a = document.createElement("div");
    a.className = "args";
    a.textContent = JSON.stringify(args, null, 2);
    det.appendChild(a);
  }
  const result = document.createElement("div");
  result.className = "result";
  det.appendChild(result);
  parentExtras.appendChild(det);
  if (stickToBottom) {
    chatEl.scrollTop = chatEl.scrollHeight;
  }
  return { det, sum, result };
}

function addThinkingBubble(parentExtras) {
  const det = document.createElement("details");
  det.className = "thinking";
  const sum = document.createElement("summary");
  sum.textContent = t("status.thinking");
  const body = document.createElement("div");
  det.append(sum, body);
  parentExtras.appendChild(det);
  if (stickToBottom) {
    chatEl.scrollTop = chatEl.scrollHeight;
  }
  return body;
}

function parseSseEvent(chunk) {
  const events = [];
  const lines = chunk.split("\n");
  let dataBuffer = "";

  function flush() {
    if (dataBuffer !== "") {
      events.push(dataBuffer);
      dataBuffer = "";
    }
  }

  for (const line of lines) {
    if (line === "") {
      flush();
    } else if (line.startsWith("data: ")) {
      const payload = line.slice(6);
      dataBuffer = dataBuffer === "" ? payload : dataBuffer + "\n" + payload;
    }
    // Lines starting with ':' are comments (e.g. keepalive). All other field
    // lines are ignored because we only care about 'data:' payloads.
  }
  flush();
  return events;
}

async function loadSessions() {
  try {
    const res = await fetch("/api/sessions");
    if (!res.ok) throw new Error(res.statusText);
    const data = await res.json();
    renderSessionList(data.sessions || []);
  } catch (err) {
    console.error("failed to load sessions", err);
    renderSessionList([]);
  }
}

function renderSessionList(sessions) {
  sessionListEl.innerHTML = "";
  if (!sessions.length) {
    const li = document.createElement("li");
    li.className = "empty";
    li.textContent = t("chat.no_sessions");
    sessionListEl.appendChild(li);
    return;
  }
  for (const s of sessions) {
    const li = document.createElement("li");
    li.dataset.id = s.id;
    if (s.id === currentSessionId) li.classList.add("active");
    const title = document.createElement("span");
    title.className = "title";
    title.textContent = s.title || s.id;
    const del = document.createElement("button");
    del.type = "button";
    del.className = "delete";
    del.textContent = t("common.delete");
    del.title = t("chat.delete_session");
    del.setAttribute("aria-label", t("chat.delete_session"));
    li.append(title, del);
    sessionListEl.appendChild(li);
  }
}

async function createSession() {
  document.dispatchEvent(new Event("chat-session-change"));
  try {
    const res = await csrfFetch("/api/sessions", { method: "POST" });
    if (!res.ok) throw new Error(res.statusText);
    const session = await res.json();
    await loadSessions();
    await selectSession(session.id);
  } catch (err) {
    console.error("failed to create session", err);
    alert(t("chat.create_failed"));
  }
}

function openDeleteSessionDialog(id, trigger) {
  pendingDeleteSessionId = id;
  deleteSessionTrigger = trigger;
  deleteSessionStatus.textContent = "";
  deleteSessionConfirmBtn.disabled = false;
  deleteSessionModal.classList.add("open");
  deleteSessionModal.setAttribute("aria-hidden", "false");
  deleteSessionConfirmBtn.focus();
}

function closeDeleteSessionDialog({ restoreFocus = true } = {}) {
  deleteSessionModal.classList.remove("open");
  deleteSessionModal.setAttribute("aria-hidden", "true");
  pendingDeleteSessionId = null;
  deleteSessionStatus.textContent = "";
  if (restoreFocus && deleteSessionTrigger?.isConnected) {
    deleteSessionTrigger.focus();
  }
  deleteSessionTrigger = null;
}

async function deleteSession(id) {
  document.dispatchEvent(new Event("chat-session-change"));
  try {
    const res = await csrfFetch(`/api/sessions/${id}`, { method: "DELETE" });
    if (!res.ok) throw new Error(res.statusText);
    if (currentSessionId === id) {
      currentSessionId = null;
      currentSession = null;
      chatEl.innerHTML = "";
      pendingFiles = [];
      renderAttachments();
      updateTokenGauge(0, 0);
      updateContextBudget(null);
    }
    await loadSessions();
    return true;
  } catch (err) {
    console.error("failed to delete session", err);
    deleteSessionStatus.textContent = t("chat.delete_failed");
    return false;
  }
}

async function selectSession(id) {
  document.dispatchEvent(new Event("chat-session-change"));
  const selection = ++sessionSelectionRequest;
  try {
    const res = await fetch(`/api/sessions/${id}`);
    if (!res.ok) throw new Error(res.statusText);
    const session = await res.json();
    if (selection !== sessionSelectionRequest) return;
    if (currentSessionId !== session.id) {
      pendingFiles = [];
      savedFilesEl.open = false;
    }
    currentSessionId = session.id;
    currentSession = session;
    stickToBottom = true;
    renderSession();
    renderAttachments();
    renderSessionList((await (await fetch("/api/sessions")).json()).sessions || []);
  } catch (err) {
    console.error("failed to select session", err);
  }
}

function escapeHtml(text) {
  return text
    .replace(/&/g, String.fromCharCode(38, 97, 109, 112, 59))
    .replace(/</g, String.fromCharCode(38, 108, 116, 59))
    .replace(/>/g, String.fromCharCode(38, 103, 116, 59))
    .replace(/"/g, String.fromCharCode(38, 113, 117, 111, 116, 59))
    .replace(/'/g, "&#039;");
}

function _renderAssistantContent(body, content) {
  const safeContent = content || "";
  if (!safeContent.trim()) {
    body.textContent = t("chat.no_response");
    body.style.color = "var(--muted)";
    body.style.fontStyle = "italic";
    return;
  }
  body.style.color = "";
  body.style.fontStyle = "";
  if (safeContent.startsWith("[ERROR]")) {
    const lines = safeContent.slice(7).split("\n").filter((l) => l.trim());
    body.innerHTML = "";
    for (const line of lines) {
      const span = document.createElement("span");
      span.style.color = "#f85149";
      span.textContent = line;
      body.appendChild(span);
      body.appendChild(document.createElement("br"));
    }
  } else {
    body.innerHTML = renderMarkdown(safeContent);
    highlightIn(body);
    renderMathIn(body);
  }
}

function _fileContentUrl(fileId) {
  return `/api/sessions/${encodeURIComponent(currentSessionId)}/files/${encodeURIComponent(fileId)}/content`;
}

const previewImageMimes = new Set([
  "image/png", "image/x-png", "image/jpeg", "image/jpg", "image/gif",
  "image/bmp", "image/webp", "image/tiff",
]);
const previewAudioMimes = new Set([
  "audio/mpeg", "audio/wav", "audio/x-wav", "audio/ogg", "audio/mp4", "audio/flac",
]);

function renderMediaFiles(parent, files) {
  const mediaFiles = (files || []).filter((file) => {
    const mime = String(file?.mime || "").toLowerCase();
    return previewImageMimes.has(mime) || previewAudioMimes.has(mime);
  });
  if (!mediaFiles.length) return;

  const container = document.createElement("div");
  container.className = "message-media";
  for (const file of mediaFiles) {
    let media;
    if (previewImageMimes.has(String(file.mime).toLowerCase())) {
      media = document.createElement("img");
      media.alt = file.name || t("chat.image_attachment", "Attached image");
      media.loading = "lazy";
    } else {
      media = document.createElement("audio");
      media.controls = true;
      media.preload = "metadata";
    }
    media.src = _fileContentUrl(file.id);
    container.appendChild(media);

    if (file.name) {
      const label = document.createElement("div");
      label.className = "media-label";
      label.textContent = file.name;
      container.appendChild(label);
    }
  }
  parent.appendChild(container);
}

function renderSession() {
  chatEl.innerHTML = "";
  if (!currentSession) {
    updateTokenGauge(0, 0);
    updateContextBudget(null);
    return;
  }
  const msgs = currentSession.messages || [];
  for (const m of msgs) {
    if (m.role === "user") {
      const { body, div } = addMessage("user", m.content || "", true);
      const content = m.content || "";
      try {
        body.innerHTML = renderMarkdown(content);
        highlightIn(body);
        renderMathIn(body);
      } catch (renderErr) {
        console.error("failed to render user message", renderErr);
        body.textContent = content;
      }
      if (m.attachments && m.attachments.length) {
        const info = document.createElement("div");
        info.style.fontSize = "12px";
        info.style.color = "var(--muted)";
        info.style.marginTop = "6px";
        const names = m.attachments
          .map((fid) => {
            const f = (currentSession.files || []).find((x) => x.id === fid);
            return f ? f.name : fid;
          })
          .join(", ");
        info.textContent = t("chat.attachment_label", "Attached: {names}").replace("{names}", names);
        body.appendChild(info);
        const attachedFiles = m.attachments
          .map((fid) => (currentSession.files || []).find((x) => x.id === fid))
          .filter(Boolean);
        renderMediaFiles(body, attachedFiles);
        const filesPart = t("chat.attachment_files", "Attached files: {names}").replace("{names}", names);
        div.dataset.rawText = (m.content || "") + "\n\n" + filesPart;
      }
    } else if (m.role === "assistant") {
      const { body } = addMessage("assistant", m.content || "", true);
      try {
        _renderAssistantContent(body, m.content);
      } catch (renderErr) {
        console.error("failed to render assistant message", renderErr);
        body.textContent = m.content || "";
      }
      if (m.attachments && m.attachments.length) {
        const attachedFiles = m.attachments
          .map((fid) => (currentSession.files || []).find((x) => x.id === fid))
          .filter(Boolean);
        renderMediaFiles(body, attachedFiles);
      }
    }
  }
  updateTokenGaugeFromSession();
}

function renderAttachments() {
  attachmentsEl.innerHTML = "";
  for (const f of pendingFiles) {
    const chip = document.createElement("span");
    chip.className = "attachment-chip";
    chip.textContent = f.name;
    const remove = document.createElement("span");
    remove.className = "remove";
    remove.textContent = "×";
    remove.addEventListener("click", () => {
      pendingFiles = pendingFiles.filter((x) => x !== f);
      renderAttachments();
    });
    chip.appendChild(remove);
    attachmentsEl.appendChild(chip);
  }
  const previous = savedFileSelect.value;
  const files = currentSession?.files || [];
  const names = new Map();
  for (const file of files) names.set(file.name, (names.get(file.name) || 0) + 1);
  savedFileSelect.replaceChildren();
  for (const file of files) {
    const option = document.createElement("option");
    option.value = file.id;
    const duplicate = names.get(file.name) > 1;
    option.textContent = duplicate ? `${file.name} (${file.id.slice(0, 8)})` : file.name;
    savedFileSelect.appendChild(option);
  }
  if (files.some((file) => file.id === previous)) savedFileSelect.value = previous;
  savedFilesEl.hidden = files.length === 0;
  updateSavedFileControls();
}

function updateSavedFileControls() {
  const id = savedFileSelect.value;
  const file = currentSession?.files?.find((item) => item.id === id);
  savedFileAttach.disabled = !id || pendingFiles.some((file) => file.id === id);
  if (id) savedFileDownload.href = `${_fileContentUrl(id)}?download=1`;
  else savedFileDownload.removeAttribute("href");
  const text = file?.category === "document" ? file.text || "" : "";
  savedFilePreview.hidden = !text;
  savedFilePreviewText.textContent = text.length > 4000 ? `${text.slice(0, 4000)}\n…` : text;
}

savedFileSelect.addEventListener("change", updateSavedFileControls);
savedFileAttach.addEventListener("click", () => {
  const file = currentSession?.files?.find((item) => item.id === savedFileSelect.value);
  if (!file || pendingFiles.some((item) => item.id === file.id)) return;
  pendingFiles.push({ id: file.id, name: file.name });
  renderAttachments();
});

async function uploadFiles(files) {
  if (!currentSessionId) {
    await createSession();
  }
  if (!currentSessionId) return;
  const sessionId = currentSessionId;

  const form = new FormData();
  for (const file of files) {
    form.append("files", file);
  }
  try {
    const res = await csrfFetch(`/api/sessions/${sessionId}/files`, {
      method: "POST",
      body: form,
    });
    if (!res.ok) throw new Error(res.statusText);
    const data = await res.json();
    if (currentSessionId !== sessionId) return;
    for (const f of data.files || []) {
      if (f.error) {
        alert(`${f.name}: ${f.error}`);
        continue;
      }
      pendingFiles.push({ id: f.id, name: f.name });
    }
    renderAttachments();
    await selectSession(sessionId);
  } catch (err) {
    console.error("failed to upload files", err);
    alert(t("chat.upload_failed"));
  }
}

fileInput.addEventListener("change", () => {
  if (fileInput.files && fileInput.files.length) {
    uploadFiles(fileInput.files);
    fileInput.value = "";
  }
});

newSessionBtn.addEventListener("click", createSession);

chatEl.addEventListener("scroll", () => {
  const threshold = 50;
  stickToBottom = chatEl.scrollTop + chatEl.clientHeight >= chatEl.scrollHeight - threshold;
});

menuBtn.addEventListener("click", () => {
  sidebar.classList.add("open");
  sidebarBackdrop.classList.add("active");
});

sidebarBackdrop.addEventListener("click", () => {
  sidebar.classList.remove("open");
  sidebarBackdrop.classList.remove("active");
});

sessionListEl.addEventListener("click", (e) => {
  const deleteButton = e.target.closest(".delete");
  if (deleteButton) {
    e.preventDefault();
    e.stopPropagation();
    const li = deleteButton.closest("li");
    if (li?.dataset.id) openDeleteSessionDialog(li.dataset.id, deleteButton);
    return;
  }
  const li = e.target.closest("li");
  if (li?.dataset.id) {
    selectSession(li.dataset.id);
    sidebar.classList.remove("open");
    sidebarBackdrop.classList.remove("active");
  }
});

deleteSessionCancelBtn.addEventListener("click", () => closeDeleteSessionDialog());

deleteSessionConfirmBtn.addEventListener("click", async () => {
  const id = pendingDeleteSessionId;
  if (!id || deleteSessionConfirmBtn.disabled) return;
  deleteSessionConfirmBtn.disabled = true;
  deleteSessionModal.setAttribute("aria-busy", "true");
  const deleted = await deleteSession(id);
  deleteSessionModal.removeAttribute("aria-busy");
  deleteSessionConfirmBtn.disabled = false;
  if (deleted) closeDeleteSessionDialog({ restoreFocus: false });
});

deleteSessionModal.addEventListener("click", (e) => {
  if (e.target === deleteSessionModal) closeDeleteSessionDialog();
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && deleteSessionModal.classList.contains("open")) {
    closeDeleteSessionDialog();
  }
});

modelSelect.addEventListener("change", loadModelCapabilities);

async function send() {
  if (document.getElementById("math-editor-dialog")?.open) return;
  const text = inputEl.value.trim();
  if (!text && !pendingFiles.length) return;
  if (modelSelect.disabled || !modelSelect.value) return;

  if (!currentSessionId) {
    await createSession();
  }
  if (!currentSessionId) return;

  if (text) inputEl.value = "";
  sendBtn.disabled = true;
  cancelBtn.disabled = false;
  abortController = new AbortController();
  stickToBottom = true;

  const fileIds = pendingFiles.map((f) => f.id);
  let displayContent = text;
  let userRawText = text;
  if (pendingFiles.length) {
    const names = pendingFiles.map((f) => f.name).join(", ");
    const filesPart = t("chat.attachment_files", "Attached files: {names}").replace("{names}", names);
    displayContent += (text ? "\n\n" : "") + filesPart;
    userRawText += (text ? "\n\n" : "") + filesPart;
  }
  const { body: userBody, div: userDiv, copyBtn: userCopyBtn } = addMessage("user", userRawText);
  userBody.innerHTML = renderMarkdown(displayContent);
  renderMathIn(userBody);
  highlightIn(userBody);

  pendingFiles = [];
  renderAttachments();

  const { body: assistantBody, extras: assistantExtras, div: assistantDiv, copyBtn: assistantCopyBtn } = addMessage("assistant");
  assistantBody.textContent = "…";
  let assistantText = "";
  let thinkingBody = null;
  const pendingTools = [];
  let gotError = false;
  let tokenCount = null;
  let numCtx = 0;

  const model = modelSelect.value;
  const think = thinkToggle.checked;

  const requestBody = JSON.stringify({
    model,
    messages: text ? [{ role: "user", content: text }] : [],
    think,
    session_id: currentSessionId,
    file_ids: fileIds,
  });

  let res;
  try {
    res = await csrfFetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: requestBody,
      signal: abortController.signal,
    });
  } catch (err) {
    assistantBody.textContent =
      err.name === "AbortError"
        ? t("chat.stopped")
        : t("chat.error_prefix", "Error: {message}").replace("{message}", err.message);
    assistantDiv.dataset.rawText = assistantBody.textContent;
    if (assistantCopyBtn) assistantCopyBtn.hidden = false;
    abortController = null;
    cancelBtn.disabled = true;
    sendBtn.disabled = false;
    inputEl.focus();
    return;
  }

  if (!res.ok || !res.body) {
    assistantBody.textContent = t("chat.error_prefix", "Error: {message}").replace("{message}", res.status);
    assistantDiv.dataset.rawText = assistantBody.textContent;
    if (assistantCopyBtn) assistantCopyBtn.hidden = false;
    abortController = null;
    cancelBtn.disabled = true;
    sendBtn.disabled = false;
    inputEl.focus();
    return;
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  let placeholderCleared = false;
  let streamRafId = null;
  let stopped = false;
  abortController.signal.addEventListener("abort", () => {
    stopped = true;
    buffer = "";
    if (streamRafId !== null) {
      cancelAnimationFrame(streamRafId);
      streamRafId = null;
    }
    assistantBody.textContent = assistantText || t("chat.stopped");
  }, { once: true });

  function flushStreamFrame() {
    streamRafId = null;
    if (stopped) return;
    if (!placeholderCleared) {
      assistantBody.innerHTML = "";
      placeholderCleared = true;
    }
    // Remove the "waiting" placeholder once actual content starts arriving.
    const waiting = assistantBody.querySelector(".waiting-msg");
    if (waiting) {
      waiting.remove();
    }
    // During the stream we render raw text only. Full markdown, syntax
    // highlighting and math rendering are deferred to the final renderSession()
    // call so mobile WebKit is not overwhelmed by rebuilding the DOM for
    // every single token.
    assistantBody.textContent = assistantText;
    assistantBody.style.whiteSpace = "pre-wrap";
    if (stickToBottom) {
      chatEl.scrollTop = chatEl.scrollHeight;
    }
  }

  function scheduleStreamUpdate() {
    if (streamRafId === null) {
      streamRafId = requestAnimationFrame(flushStreamFrame);
    }
  }

  function appendDelta(content) {
    if (stopped) return;
    assistantText += content;
    scheduleStreamUpdate();
  }

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done || stopped) break;
      buffer += decoder.decode(value, { stream: true });

      const endIndex = buffer.lastIndexOf("\n\n");
      if (endIndex === -1) continue;
      const chunk = buffer.slice(0, endIndex);
      buffer = buffer.slice(endIndex + 2);

      for (const payload of parseSseEvent(chunk)) {
        if (!payload.trim()) continue;
        let ev;
        try {
          ev = JSON.parse(payload);
        } catch (e) {
          console.warn("failed to parse SSE payload", payload, e);
          continue;
        }

        if (ev.type === "tool_start") {
          const bubble = addToolBubble(assistantExtras, ev.name, ev.arguments);
          pendingTools.push(bubble);
        } else if (ev.type === "tool_end") {
          const b = pendingTools.shift();
          if (b) {
            b.sum.textContent = b.sum.textContent.replace(
              t("status.running", "Running…"),
              t("status.done")
            );
            b.result.textContent = (ev.result || "").slice(0, 2000);
            renderMediaFiles(b.result, ev.media || []);
            if (stickToBottom) {
              chatEl.scrollTop = chatEl.scrollHeight;
            }
          }
          // Show a placeholder while waiting for the next ollama response so
          // the UI does not look frozen between tool execution and deltas.
          if (!placeholderCleared) {
            assistantBody.innerHTML = "";
            placeholderCleared = true;
          }
          if (assistantBody.querySelector(".waiting-msg") === null) {
            const waiting = document.createElement("span");
            waiting.className = "waiting-msg";
            waiting.style.color = "var(--muted)";
            waiting.style.fontStyle = "italic";
            waiting.textContent = t("chat.generating");
            assistantBody.appendChild(waiting);
          }
        } else if (ev.type === "context_budget") {
          updateContextBudget(ev);
        } else if (ev.type === "status") {
          if (!placeholderCleared) {
            assistantBody.innerHTML = "";
            placeholderCleared = true;
          }
          if (assistantBody.querySelector(".waiting-msg") === null) {
            const waiting = document.createElement("span");
            waiting.className = "waiting-msg";
            waiting.style.color = "var(--muted)";
            waiting.style.fontStyle = "italic";
            waiting.textContent = ev.message || t("chat.processing");
            assistantBody.appendChild(waiting);
          }
        } else if (ev.type === "warning") {
          gotError = true;
          if (!placeholderCleared) {
            assistantBody.innerHTML = "";
            placeholderCleared = true;
          }
          const span = document.createElement("span");
          span.className = "warning-msg";
          span.style.color = "#f0883e";
          span.textContent = ev.message || t("status.empty_response");
          assistantBody.appendChild(span);
        } else if (ev.type === "thinking") {
          if (!thinkingBody) thinkingBody = addThinkingBubble(assistantExtras);
          thinkingBody.textContent += ev.content;
          scheduleStreamUpdate();
        } else if (ev.type === "delta") {
          appendDelta(ev.content);
        } else if (ev.type === "error") {
          gotError = true;
          if (!placeholderCleared) {
            assistantBody.innerHTML = "";
            placeholderCleared = true;
          }
          const span = document.createElement("span");
          span.style.color = "#f85149";
          span.textContent = t("chat.error_prefix", "Error: {message}").replace("{message}", ev.message);
          assistantBody.appendChild(span);
        } else if (ev.type === "done") {
          updateContextBudget(ev.context_budget);
          if (ev.prompt_eval_count != null && ev.eval_count != null) {
            tokenCount = {
              prompt_eval_count: ev.prompt_eval_count,
              eval_count: ev.eval_count,
              total_count: ev.prompt_eval_count + ev.eval_count,
            };
          }
          if (ev.num_ctx != null) {
            numCtx = ev.num_ctx;
          }
          break;
        }
      }
    }
  } catch (err) {
    if (err.name === "AbortError") {
      assistantBody.textContent = assistantText || t("chat.stopped");
    } else {
      assistantBody.textContent = t("chat.error_prefix", "Error: {message}").replace("{message}", err.message);
    }
    assistantDiv.dataset.rawText = assistantBody.textContent;
  }

  // Flush any trailing SSE data that did not end with a double newline.
  let hadTrailingDelta = false;
  if (!stopped && buffer.trim()) {
    for (const payload of parseSseEvent(buffer)) {
      if (!payload.trim()) continue;
      let ev;
      try {
        ev = JSON.parse(payload);
      } catch {
        continue;
      }
      if (ev.type === "delta") {
        assistantText += ev.content;
        hadTrailingDelta = true;
      } else if (ev.type === "context_budget") {
        updateContextBudget(ev);
      } else if (ev.type === "done") {
        updateContextBudget(ev.context_budget);
        if (ev.prompt_eval_count != null && ev.eval_count != null) {
          tokenCount = {
            prompt_eval_count: ev.prompt_eval_count,
            eval_count: ev.eval_count,
            total_count: ev.prompt_eval_count + ev.eval_count,
          };
        }
        if (ev.num_ctx != null) {
          numCtx = ev.num_ctx;
        }
      }
    }
  }
  // Cancel any pending animation frame and render the trailing text immediately
  // so the user does not see raw text linger before renderSession() rebuilds
  // the pane.
  if (hadTrailingDelta && streamRafId !== null) {
    cancelAnimationFrame(streamRafId);
    streamRafId = null;
  }
  if (assistantText) {
    flushStreamFrame();
  }

  if (!stopped && !assistantText && !pendingTools.length && !thinkingBody && !gotError) {
    assistantBody.textContent = t("chat.no_response");
  }

  assistantDiv.dataset.rawText = assistantText || assistantBody.textContent || "";
  if (assistantCopyBtn) {
    assistantCopyBtn.hidden = false;
  }
  if (userCopyBtn) {
    userCopyBtn.hidden = false;
  }

  abortController = null;
  cancelBtn.disabled = true;
  sendBtn.disabled = false;
  inputEl.focus();

  // Preserve any error message that was rendered during the stream so it is
  // not lost when renderSession() rebuilds the chat pane.
  const errorHtml = gotError ? assistantBody.innerHTML : null;

  if (!stopped) await selectSession(currentSessionId);

  if (tokenCount) {
    updateTokenGauge(tokenCount.prompt_eval_count, numCtx);
  }

  if (errorHtml && chatEl.lastElementChild) {
    const lastBody = chatEl.lastElementChild.querySelector(".body");
    if (lastBody && lastBody.textContent.trim() === t("chat.no_response")) {
      lastBody.innerHTML = errorHtml;
    }
  }
}

formEl.addEventListener("submit", (e) => {
  e.preventDefault();
  send();
});

async function clearMessages() {
  if (!currentSessionId) {
    chatEl.innerHTML = "";
    pendingFiles = [];
    renderAttachments();
    updateTokenGauge(0, 0);
    updateContextBudget(null);
    return;
  }

  try {
    const res = await csrfFetch(`/api/sessions/${currentSessionId}/messages`, {
      method: "DELETE",
    });
    if (!res.ok) throw new Error(res.statusText);
    const data = await res.json();
    if (!data.cleared) throw new Error(t("chat.clear_failed"));

    if (currentSession) {
      currentSession.messages = [];
      currentSession.files = [];
    }
    pendingFiles = [];
    chatEl.innerHTML = "";
    renderAttachments();
    updateTokenGauge(0, 0);
    updateContextBudget(null);
  } catch (err) {
    console.error("failed to clear messages", err);
    alert(t("chat.clear_messages_failed"));
  }
}

clearBtn.addEventListener("click", clearMessages);

cancelBtn.addEventListener("click", () => {
  if (abortController) {
    abortController.abort();
  }
});

let displayedContextBudget = null;

function updateContextBudget(budget) {
  const panel = document.getElementById("context-budget");
  if (!panel) return;
  displayedContextBudget = budget || null;
  if (!budget) {
    panel.hidden = true;
    panel.open = false;
    return;
  }
  updateTokenGauge(budget.input_tokens, budget.effective_context, true);
}

function updateTokenGauge(promptEvalCount, numCtx, estimated = false) {
  const panel = document.getElementById("context-budget");
  const gaugeEl = document.getElementById("token-gauge");
  const textEl = gaugeEl ? gaugeEl.querySelector(".gauge-text") : null;
  const fgEl = gaugeEl ? gaugeEl.querySelector(".gauge-fg") : null;
  if (!panel || !gaugeEl || !textEl || !fgEl) return;

  if (!numCtx) {
    panel.hidden = true;
    panel.open = false;
    return;
  }
  panel.hidden = false;
  const ratio = Math.min(Math.max(promptEvalCount / numCtx, 0), 1);
  const percent = `${Math.round(ratio * 100)}%`;
  const title = t(estimated ? "budget.title" : "budget.usage_title");
  gaugeEl.title = `${title}: ${percent}`;
  gaugeEl.setAttribute("aria-label", gaugeEl.title);
  textEl.textContent = percent;
  const dash = ratio * 100;
  fgEl.style.strokeDasharray = `${dash} ${100 - dash}`;
  fgEl.style.strokeDashoffset = "0";

  const fmt = (n) => Number(n || 0).toLocaleString();
  const rows = [
    [t("budget.input"), `${fmt(promptEvalCount)} ${t("budget.unit")}`],
    [t("budget.capacity"), `${fmt(numCtx)} ${t("budget.unit")}`],
  ];
  const budget = displayedContextBudget;
  if (budget) {
    const limit = budget.input_limit ?? budget.effective_context -
      (budget.response_reserve || 0) - (budget.safety_margin || 0);
    const usageLimit = budget.context_usage_limit ?? limit / budget.effective_context;
    rows.splice(1, 0, [t("budget.limit"), `${Math.round(usageLimit * 100)}%`]);
    if (budget.stop_reason) rows.push([t("budget.reason"), t(`budget.reasons.${budget.stop_reason}`)]);
  }
  document.getElementById("budget-details").textContent =
    rows.map(([key, value]) => `${key}: ${value}`).join("\n");

  if (ratio >= 0.8) {
    fgEl.style.stroke = "var(--danger)";
  } else if (ratio >= 0.5) {
    fgEl.style.stroke = "#f0883e";
  } else {
    fgEl.style.stroke = "var(--accent)";
  }
}

function updateTokenGaugeFromSession() {
  updateContextBudget(null);
  if (!currentSession) {
    updateTokenGauge(0, 0);
    return;
  }
  const tc = currentSession.token_count;
  const messages = currentSession.messages || [];
  const assistantMessages = messages.filter((m) => m.role === "assistant");

  if (tc && tc.num_ctx) {
    updateContextBudget(tc.context_budget);
    if (tc.prompt_eval_count != null) updateTokenGauge(tc.prompt_eval_count, tc.num_ctx);
    return;
  }

  // Fall back to the most recent assistant message token_count when the
  // session aggregate is missing (e.g. older sessions).
  let fallback = null;
  for (let i = assistantMessages.length - 1; i >= 0; i--) {
    const mtc = assistantMessages[i].token_count;
    if (mtc && mtc.num_ctx) {
      fallback = mtc;
      break;
    }
  }
  if (fallback) {
    updateContextBudget(fallback.context_budget);
    if (fallback.prompt_eval_count != null) updateTokenGauge(fallback.prompt_eval_count, fallback.num_ctx);
    return;
  }

  // Hide gauge only when the session has no chat history at all.
  if (messages.length === 0) {
    updateTokenGauge(0, 0);
    updateContextBudget(null);
    return;
  }

  // Keep the current gauge value for sessions that have messages but no
  // token data yet, so the gauge does not flicker during session switching.
}

loadSessions();
loadModelCapabilities();
