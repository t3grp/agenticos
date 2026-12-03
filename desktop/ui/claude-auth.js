import { languageOf, translated } from "./language.js";

const { invoke } = window.__TAURI__.core;
const { listen } = window.__TAURI__.event;
const byId = (id) => document.getElementById(id);
const startButton = byId("start");
const cancelButton = byId("cancel");
const closeButton = byId("close");
const output = byId("output");
const error = byId("error");
const codeForm = byId("code-form");
const codeInput = byId("code");
const language = languageOf(navigator.language);
const expiredCopy = translated("This sign-in session has expired. Close this window and try again.", language);
let sessionId = null;
let unlisten = null;
let running = false;
let exited = false;

for (const element of document.querySelectorAll("[data-copy]")) {
  const source = element.dataset.copy;
  element.textContent = translated(source, language);
}
for (const element of document.querySelectorAll("[data-placeholder]")) {
  element.placeholder = translated(element.dataset.placeholder, language);
}
output.setAttribute("aria-label", translated(output.dataset.ariaCopy, language));
document.documentElement.lang = language;
document.title = translated("Sign in to Claude Code", language);

function showError(message, expired = false) {
  error.textContent = String(message);
  error.hidden = false;
  if (expired) {
    startButton.hidden = true;
    cancelButton.hidden = true;
    closeButton.hidden = false;
  }
}

function reset(id) {
  unlisten?.();
  unlisten = null;
  sessionId = id;
  running = false;
  exited = false;
  output.textContent = "";
  error.hidden = true;
  codeInput.value = "";
  startButton.hidden = false;
  startButton.disabled = false;
  cancelButton.hidden = true;
  closeButton.hidden = true;
  codeForm.hidden = true;
}

void invoke("claude_cli_auth_pending").then((id) => {
  if (typeof id === "string") reset(id);
  else showError(expiredCopy, true);
}).catch(showError);

startButton.addEventListener("click", async () => {
  if (!sessionId || running) return;
  startButton.disabled = true;
  error.hidden = true;
  try {
    unlisten = await listen("claude-cli-auth", ({ payload }) => {
      if (payload?.sessionId !== sessionId) return;
      if (payload.kind === "output" && typeof payload.text === "string") {
        output.textContent = `${output.textContent}${payload.text}`.slice(-16_000);
        output.scrollTop = output.scrollHeight;
      } else if (payload.kind === "exited") {
        exited = true;
        running = false;
        startButton.hidden = true;
        codeForm.hidden = true;
        cancelButton.hidden = true;
        closeButton.hidden = false;
      }
    });
    await invoke("claude_cli_auth_start", { sessionId });
    if (!exited) {
      running = true;
      startButton.hidden = true;
      codeForm.hidden = false;
      cancelButton.hidden = false;
      codeInput.focus();
    }
  } catch (reason) {
    unlisten?.();
    unlisten = null;
    startButton.disabled = false;
    showError(reason);
  }
});

codeForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!sessionId || !running || !codeInput.value.trim()) return;
  const text = codeInput.value.trim();
  codeInput.value = "";
  try { await invoke("claude_cli_auth_input", { sessionId, text }); }
  catch (reason) { showError(reason); }
});

async function close() {
  try { await invoke("claude_cli_auth_close"); }
  catch (reason) { showError(reason); }
}

cancelButton.addEventListener("click", () => void close());
closeButton.addEventListener("click", () => void close());
