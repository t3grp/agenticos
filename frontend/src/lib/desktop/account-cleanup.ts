import { invokeShell, isDesktopShell, isMobileShell, readShellInfo } from "./shell";

let pending: Promise<void> | null = null;

/** All session-loss paths share native revocation, including expired cookies. */
export function clearNativeAccount(): Promise<void> {
  if (pending) return pending;
  const shell = readShellInfo();
  const command = isDesktopShell(shell)
    ? "device_unlink"
    : isMobileShell(shell)
      ? "clear_push_session"
      : null;
  if (!command) return Promise.resolve();
  const cleanup = [invokeShell(command)];
  if (isDesktopShell(shell)) {
    for (const [feature, cancel] of [
      ["claude_cli_auth_enabled", "claude_cli_auth_cancel"],
      ["claude_cli_runtime_enabled", "claude_cli_runtime_cancel"],
    ]) {
      cleanup.push(
        invokeShell(feature)
          .catch(() => false)
          .then((enabled) => enabled === true ? invokeShell(cancel) : undefined),
      );
    }
  }
  pending = Promise.all(cleanup)
    .then(() => undefined)
    .finally(() => {
      pending = null;
    });
  return pending;
}
