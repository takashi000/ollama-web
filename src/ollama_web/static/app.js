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
let selectingSessionId = null;
let pendingFiles = [];
let chatSubscription = null;
let selectedJob = null;
let stoppingJob = null;
let creatingForSend = false;
const submittingSessions = new Set();
const retrySubmissions = new Map();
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
  const selection = sessionSelectionRequest;
  document.dispatchEvent(new Event("chat-session-change"));
  try {
    const res = await csrfFetch("/api/sessions", { method: "POST" });
    if (!res.ok) throw new Error(res.statusText);
    const session = await res.json();
    await loadSessions();
    if (selection === sessionSelectionRequest) await selectSession(session.id);
    return session.id;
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
      sessionSelectionRequest++;
      selectingSessionId = null;
      followChatJob(null);
      currentSessionId = null;
      currentSession = null;
      updateChatControls();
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

async function selectSession(id, submittedJob = null) {
  document.dispatchEvent(new Event("chat-session-change"));
  const selection = ++sessionSelectionRequest;
  selectingSessionId = id;
  updateChatControls();
  try {
    const res = await csrfFetch(`/api/sessions/${id}`);
    if (res.status === 404 && selection === sessionSelectionRequest && currentSessionId === id) {
      selectingSessionId = null;
      currentSessionId = null;
      currentSession = null;
      pendingFiles = [];
      followChatJob(null);
      renderSession();
      renderAttachments();
      await loadSessions();
      return true;
    }
    if (!res.ok) throw new Error(res.statusText);
    const session = await res.json();
    if (selection !== sessionSelectionRequest) return;
    selectingSessionId = null;
    if (currentSessionId !== session.id) {
      pendingFiles = [];
    }
    currentSessionId = session.id;
    currentSession = session;
    stickToBottom = true;
    renderSession();
    renderAttachments();
    followChatJob(session.active_chat_job || submittedJob);
    await loadSessions();
    return true;
  } catch (err) {
    console.error("failed to select session", err);
    return false;
  } finally {
    if (selection === sessionSelectionRequest && selectingSessionId !== null) {
      selectingSessionId = null;
      updateChatControls();
    }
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
      if (m.chat_status === "interrupted") {
        const status = document.createElement("div");
        status.className = "waiting-msg";
        status.textContent = t("chat.stopped");
        body.appendChild(status);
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
}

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

function updateChatControls() {
  const selecting = selectingSessionId !== null;
  sendBtn.disabled = selecting || creatingForSend ||
    submittingSessions.has(currentSessionId) || Boolean(selectedJob);
  cancelBtn.disabled = selecting || selectedJob?.state !== "running" ||
    stoppingJob === selectedJob?.job_id;
}

function followChatJob(job) {
  chatSubscription?.close();
  chatSubscription = null;
  selectedJob = job;
  updateChatControls();
  if (!job) return;

  const sessionId = currentSessionId;
  const url = `/api/sessions/${sessionId}/chat-jobs/${job.job_id}/events`;
  const source = new EventSource(url);
  chatSubscription = source;
  const isVisible = () => chatSubscription === source && currentSessionId === sessionId;
  let cursor = -1;
  let message = null;
  let content = "";
  let thinkingBody = null;
  let pendingTools = [];
  let status = "";
  let notice = "";
  let frame = null;

  function paint() {
    frame = null;
    if (!isVisible() || !message) return;
    const fallback = status || t("chat.generating");
    message.body.textContent = content || notice || fallback;
    message.body.style.whiteSpace = "pre-wrap";
    message.body.style.color = content ? "" : "var(--muted)";
    if ((content || notice) && selectedJob.state === "stopping") {
      const label = document.createElement("div");
      label.textContent = t("chat.stopping");
      label.style.color = "var(--muted)";
      message.body.appendChild(label);
    }
    if (stickToBottom) chatEl.scrollTop = chatEl.scrollHeight;
  }

  function showTool(event) {
    if (event.type === "tool_start") {
      pendingTools.push(addToolBubble(message.extras, event.name, event.arguments));
    } else {
      const bubble = pendingTools.shift();
      if (!bubble) return;
      bubble.sum.textContent = bubble.sum.textContent.replace(t("status.running"), t("status.done"));
      bubble.result.textContent = event.result || "";
      renderMediaFiles(bubble.result, event.media || []);
    }
  }

  source.onmessage = async ({ data }) => {
    if (!isVisible()) return;
    const event = JSON.parse(data);
    if (event.type === "terminal") {
      if (selectingSessionId !== null) return;
      source.close();
      chatSubscription = null;
      const selection = sessionSelectionRequest;
      const refreshed = await selectSession(sessionId);
      if (!refreshed && currentSessionId === sessionId && sessionSelectionRequest === selection + 1) {
        setTimeout(() => {
          if (currentSessionId === sessionId && selectedJob?.job_id === job.job_id &&
              !chatSubscription) followChatJob(job);
        }, 1000);
        return;
      }
      if (currentSessionId !== sessionId || sessionSelectionRequest !== selection + 1 || selectedJob) return;
      if (event.context_budget || event.num_ctx) updateTokenGaugeFromCounts(event);
      const last = currentSession.messages.at(-1);
      const savedError = last?.role === "assistant" && last.content?.startsWith("[ERROR]");
      if ((event.error && !savedError) || (event.warning && last?.role !== "assistant")) {
        const label = event.error
          ? t("chat.error_prefix", "Error: {message}").replace("{message}", event.error)
          : event.warning;
        addMessage("assistant", label, true).body.textContent = label;
      }
      return;
    }
    if (event.type === "snapshot" && !["running", "stopping"].includes(event.state)) return;
    if (event.type !== "snapshot" && event.sequence <= cursor) return;
    cursor = event.sequence;
    message ??= addMessage("assistant");
    if (event.type === "snapshot") {
      selectedJob = { job_id: job.job_id, state: event.state };
      updateChatControls();
      content = event.content;
      status = event.status;
      notice = event.error || event.warning;
      message.extras.replaceChildren();
      pendingTools = [];
      thinkingBody = event.thinking ? addThinkingBubble(message.extras) : null;
      if (thinkingBody) thinkingBody.textContent = event.thinking;
      for (const tool of event.tools) showTool(tool);
      if (event.context_budget) updateContextBudget(event.context_budget);
    } else if (event.type === "delta") {
      content += event.content;
      status = "";
    } else if (event.type === "thinking") {
      thinkingBody ??= addThinkingBubble(message.extras);
      thinkingBody.textContent += event.content;
    } else if (event.type === "status") {
      status = event.message;
    } else if (event.type === "context_budget") {
      updateContextBudget(event);
    } else if (event.type === "warning" || event.type === "error") {
      notice = event.message;
    } else if (event.type === "tool_start" || event.type === "tool_end") {
      showTool(event);
    } else if (event.type === "job_state") {
      selectedJob = { job_id: job.job_id, state: event.state };
      updateChatControls();
    }
    if (selectedJob.state === "stopping") status = t("chat.stopping");
    if (frame === null) frame = requestAnimationFrame(paint);
  };

  source.onerror = () => {
    if (!isVisible() || source.readyState !== EventSource.CLOSED) return;
    // A deleted conversation or expired login will reject the SSE request.
    void selectSession(sessionId);
  };
}

async function send() {
  if (sendBtn.disabled || document.getElementById("math-editor-dialog")?.open) return;
  const text = inputEl.value.trim();
  const files = [...pendingFiles];
  if ((!text && !files.length) || modelSelect.disabled || !modelSelect.value) return;

  const payload = JSON.stringify({
    model: modelSelect.value,
    messages: text ? [{ role: "user", content: text }] : [],
    think: thinkToggle.checked,
    file_ids: files.map((file) => file.id),
  });
  let sessionId = currentSessionId;
  if (!sessionId) {
    creatingForSend = true;
    updateChatControls();
    try {
      sessionId = await createSession();
    } finally {
      creatingForSend = false;
      updateChatControls();
    }
  }
  if (!sessionId || submittingSessions.has(sessionId)) return;

  let retry = retrySubmissions.get(sessionId);
  if (retry?.payload !== payload) {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    const id = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
    retry = { payload, id };
    retrySubmissions.set(sessionId, retry);
  }
  submittingSessions.add(sessionId);
  updateChatControls();
  try {
    const response = await csrfFetch(`/api/sessions/${sessionId}/chat-jobs`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...JSON.parse(payload), submission_id: retry.id }),
    });
    const result = await response.json();
    if (response.ok || response.status === 409) {
      retrySubmissions.delete(sessionId);
      if (currentSessionId === sessionId && !selectingSessionId) {
        if (response.ok) {
          if (inputEl.value.trim() === text) inputEl.value = "";
          pendingFiles = pendingFiles.filter((file) => !files.includes(file));
        }
        await selectSession(sessionId, response.ok ? result : null);
        if (currentSessionId === sessionId) inputEl.focus();
      }
    } else {
      throw new Error(result.error || response.status);
    }
  } catch (error) {
    if (currentSessionId === sessionId) {
      alert(t("chat.error_prefix", "Error: {message}").replace("{message}", error.message));
    }
  } finally {
    submittingSessions.delete(sessionId);
    updateChatControls();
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

  const sessionId = currentSessionId;
  try {
    const res = await csrfFetch(`/api/sessions/${sessionId}/messages`, {
      method: "DELETE",
    });
    if (!res.ok) throw new Error(res.statusText);
    const data = await res.json();
    if (!data.cleared) throw new Error(t("chat.clear_failed"));
    if (currentSessionId !== sessionId ||
        (selectingSessionId !== null && selectingSessionId !== sessionId)) return;
    sessionSelectionRequest++;
    selectingSessionId = null;
    followChatJob(null);
    retrySubmissions.delete(sessionId);

    if (currentSession) {
      currentSession.messages = [];
      currentSession.files = [];
      delete currentSession.token_count;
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

cancelBtn.addEventListener("click", async () => {
  if (cancelBtn.disabled || !selectedJob) return;
  const sessionId = currentSessionId;
  const jobId = selectedJob.job_id;
  stoppingJob = jobId;
  updateChatControls();
  try {
    const res = await csrfFetch(`/api/sessions/${sessionId}/chat-jobs/${jobId}/cancel`, {
      method: "POST",
    });
    if (!res.ok) throw new Error(res.status);
    const job = await res.json();
    if (currentSessionId !== sessionId || selectedJob?.job_id !== jobId) return;
    if (job.state === "stopping") {
      selectedJob = job;
    } else if (selectingSessionId === null) {
      await selectSession(sessionId);
    }
  } catch (error) {
    if (currentSessionId === sessionId) {
      alert(t("chat.error_prefix", "Error: {message}").replace("{message}", error.message));
    }
  } finally {
    if (stoppingJob === jobId) stoppingJob = null;
    updateChatControls();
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

function updateTokenGauge(promptEvalCount, numCtx, estimated = false, cachedCount = null) {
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
  let cacheValue = t("budget.cache_unavailable");
  if (!estimated && Number.isInteger(cachedCount) && cachedCount >= 0 &&
      Number.isInteger(promptEvalCount) && promptEvalCount > 0 && cachedCount <= promptEvalCount) {
    const cachePercent = (cachedCount / promptEvalCount).toLocaleString(undefined, {
      style: "percent",
      maximumFractionDigits: 1,
    });
    cacheValue = `${cachePercent} (${fmt(cachedCount)} / ${fmt(promptEvalCount)} ${t("budget.unit")})`;
  }
  rows.push([t("budget.cache_hit_rate"), cacheValue]);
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

function updateTokenGaugeFromCounts(counts) {
  updateContextBudget(counts?.context_budget);
  if (counts?.prompt_eval_count != null && counts.num_ctx) {
    updateTokenGauge(counts.prompt_eval_count, counts.num_ctx, false, counts.prompt_eval_cached_count);
  }
}

function updateTokenGaugeFromSession() {
  const tc = currentSession?.token_count;
  if (tc?.num_ctx) return updateTokenGaugeFromCounts(tc);

  // Fall back to the most recent assistant message token_count when the
  // session aggregate is missing (e.g. older sessions).
  const messages = currentSession?.messages || [];
  for (let i = messages.length - 1; i >= 0; i--) {
    const message = messages[i];
    if (message.role === "assistant" && message.token_count?.num_ctx) {
      return updateTokenGaugeFromCounts(message.token_count);
    }
  }
  updateTokenGaugeFromCounts(null);
}

loadSessions();
loadModelCapabilities();
