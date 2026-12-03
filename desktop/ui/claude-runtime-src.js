import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";

const { invoke } = window.__TAURI__.core;
const context = document.getElementById("context");
const error = document.getElementById("error");
const stop = document.getElementById("stop");
const terminal = new Terminal({
  allowProposedApi: false,
  convertEol: true,
  cursorBlink: true,
  fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace",
  fontSize: 14,
  scrollback: 4000,
  theme: {
    background: "#08090a",
    foreground: "#e9e9eb",
    cursor: "#f5f5f5",
    selectionBackground: "#455a7a",
  },
});

let sessionId = null;
let onSessionEvent = null;
let started = false;
let stopped = false;
const fit = new FitAddon();
const terminalElement = document.getElementById("terminal");
terminal.loadAddon(fit);
terminal.open(terminalElement);
const resizeObserver = new ResizeObserver(() => requestAnimationFrame(() => fit.fit()));
resizeObserver.observe(terminalElement);
terminal.onResize(({ cols, rows }) => {
  if (!sessionId || !started || stopped) return;
  void invoke("claude_cli_runtime_resize", { sessionId, cols, rows }).catch(showError);
});

function showError(message) {
  error.textContent = String(message);
  error.hidden = false;
}

try {
  const pending = await invoke("claude_cli_runtime_pending");
  if (!pending || typeof pending.sessionId !== "string") {
    throw new Error("This Claude Code session has expired. Close this window and open it again from a conversation.");
  }
  sessionId = pending.sessionId;
  context.textContent = `Conversation ${pending.conversationId} · ${pending.workingDirectory}`;
  onSessionEvent = ({ detail: payload }) => {
    if (payload?.sessionId !== sessionId) return;
    if (payload.kind === "output" && typeof payload.text === "string") terminal.write(payload.text);
    if (payload.kind === "exited") {
      stopped = true;
      terminal.options.disableStdin = true;
      context.textContent = "Claude Code exited. Close this window or start a new session from a conversation.";
    }
  };
  window.addEventListener("claude-cli-runtime", onSessionEvent);
  terminal.onData((data) => {
    if (sessionId && !stopped) {
      void invoke("claude_cli_runtime_input", { sessionId, data }).catch(showError);
    }
  });
  fit.fit();
  await invoke("claude_cli_runtime_start", { sessionId });
  started = true;
  await invoke("claude_cli_runtime_resize", {
    sessionId,
    cols: terminal.cols,
    rows: terminal.rows,
  });
  terminal.focus();
} catch (reason) {
  terminal.options.disableStdin = true;
  showError(reason);
}

stop.addEventListener("click", async () => {
  stopped = true;
  terminal.options.disableStdin = true;
  try {
    await invoke("claude_cli_runtime_close");
  } catch (reason) {
    showError(reason);
  }
});

window.addEventListener("beforeunload", () => {
  resizeObserver.disconnect();
  if (onSessionEvent) window.removeEventListener("claude-cli-runtime", onSessionEvent);
});
