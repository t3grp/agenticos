const { invoke } = window.__TAURI__.core;
const byId = (id) => document.getElementById(id);
const startButton = byId("start");
const cancelButton = byId("cancel");
const closeButton = byId("close");
const output = byId("output");
const error = byId("error");
const codeForm = byId("code-form");
const codeInput = byId("code");
let sessionId = null;
let onSessionEvent = null;
let running = false;
let exited = false;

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
  if (onSessionEvent) window.removeEventListener("claude-cli-auth", onSessionEvent);
  onSessionEvent = null;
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
  else showError("This sign-in session has expired. Close this window and try again.", true);
}).catch(showError);

startButton.addEventListener("click", async () => {
  if (!sessionId || running) return;
  startButton.disabled = true;
  error.hidden = true;
  try {
    onSessionEvent = ({ detail: payload }) => {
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
    };
    window.addEventListener("claude-cli-auth", onSessionEvent);
    await invoke("claude_cli_auth_start", { sessionId });
    if (!exited) {
      running = true;
      startButton.hidden = true;
      codeForm.hidden = false;
      cancelButton.hidden = false;
      codeInput.focus();
    }
  } catch (reason) {
    if (onSessionEvent) window.removeEventListener("claude-cli-auth", onSessionEvent);
    onSessionEvent = null;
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
