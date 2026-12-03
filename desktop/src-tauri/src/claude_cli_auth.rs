//! First-party Claude Code login in a packaged, local Desktop window (#328).
//!
//! The hosted console can request a login window, but it never receives PTY
//! output or auth codes. Claude Code owns browser login, code entry, refresh,
//! credentials, and billing. This path is compiled only with the explicit
//! `claude-subscription-cli` Desktop feature.

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
use serde::Serialize;
use tauri::{AppHandle, State, WebviewWindow};
#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
use tauri::{Emitter, EventTarget, Manager, WebviewUrl, WebviewWindowBuilder};
#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
use rust_pty::PtySystem;

pub const WINDOW: &str = "claude-auth";
/// Prevent inherited provider credentials and routing overrides from replacing
/// the user's direct Anthropic sign-in.
pub(crate) const AUTH_ENV_VARS_TO_REMOVE: &[&str] = &[
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_AWS_API_KEY",
    "ANTHROPIC_AWS_BASE_URL",
    "ANTHROPIC_AWS_WORKSPACE_ID",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_BEDROCK_BASE_URL",
    "ANTHROPIC_BEDROCK_MANTLE_BASE_URL",
    "ANTHROPIC_CUSTOM_HEADERS",
    "ANTHROPIC_FEDERATION_RULE_ID",
    "ANTHROPIC_FOUNDRY_API_KEY",
    "ANTHROPIC_FOUNDRY_AUTH_TOKEN",
    "ANTHROPIC_FOUNDRY_BASE_URL",
    "ANTHROPIC_FOUNDRY_RESOURCE",
    "ANTHROPIC_GOOGLE_CLOUD_BASE_URL",
    "ANTHROPIC_GOOGLE_CLOUD_LOCATION",
    "ANTHROPIC_GOOGLE_CLOUD_PROJECT",
    "ANTHROPIC_GOOGLE_CLOUD_WORKSPACE_ID",
    "ANTHROPIC_ORGANIZATION_ID",
    "ANTHROPIC_PROFILE",
    "ANTHROPIC_VERTEX_BASE_URL",
    "ANTHROPIC_VERTEX_PROJECT_ID",
    "ANTHROPIC_WORKSPACE_ID",
    "AWS_BEARER_TOKEN_BEDROCK",
    "CLAUDE_CODE_OAUTH_REFRESH_TOKEN",
    "CLAUDE_CODE_OAUTH_SCOPES",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST",
    "CLAUDE_CODE_SKIP_FOUNDRY_AUTH",
    "CLAUDE_CODE_SKIP_MANTLE_AUTH",
    "CLAUDE_CODE_SKIP_VERTEX_AUTH",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS",
    "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CODE_USE_MANTLE",
    "CLAUDE_CODE_USE_VERTEX",
];

/// Copy the current process environment without provider credentials, routing
/// overrides, or another Claude profile. Compare names case-insensitively so
/// Windows cannot retain differently cased duplicates.
pub(crate) fn filtered_process_environment() -> Vec<(std::ffi::OsString, std::ffi::OsString)> {
    std::env::vars_os()
        .filter(|(key, _)| {
            let key = key.to_string_lossy();
            !key.eq_ignore_ascii_case("CLAUDE_CONFIG_DIR")
                && !key.eq_ignore_ascii_case("TERM")
                && !AUTH_ENV_VARS_TO_REMOVE
                    .iter()
                    .any(|blocked| key.eq_ignore_ascii_case(blocked))
        })
        .collect()
}

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
pub(crate) fn pty_config(
    profile: &std::path::Path,
    working_directory: &std::path::Path,
    window_size: (u16, u16),
) -> rust_pty::PtyConfig {
    let mut builder = rust_pty::PtyConfig::builder().env_clear();
    for (key, value) in filtered_process_environment() {
        builder = builder.env(key, value);
    }
    builder
        .working_directory(working_directory)
        .env("CLAUDE_CONFIG_DIR", profile.as_os_str().to_os_string())
        .env("TERM", "xterm-256color")
        .new_session(true)
        .window_size(window_size.0, window_size.1)
        .build()
}
#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
const EVENT: &str = "claude-cli-auth";
#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
const FINISHED_EVENT: &str = "claude-cli-auth-finished";

#[derive(Default)]
pub struct Sessions {
    #[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
    inner: std::sync::Arc<SessionState>,
}

/// Stop any local login before the Desktop connection changes.
pub(crate) async fn cancel_for_connection_change(app: &AppHandle) -> Result<(), String> {
    #[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
    {
        let state = app.state::<Sessions>().inner.clone();
        let _operation = state.operation.lock().await;
        cancel_session(&state, None).await?;
        if let Some(window) = app.get_webview_window(WINDOW) {
            window.close().map_err(|_| "Could not close the private Claude sign-in window.".to_owned())?;
        }
        Ok(())
    }
    #[cfg(not(all(
        feature = "claude-subscription-cli", target_os = "windows"
    )))]
    {
        let _ = app;
        Ok(())
    }
}

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
#[derive(Default)]
struct SessionState {
    operation: tokio::sync::Mutex<()>,
    pending: tokio::sync::Mutex<Option<PendingSession>>,
    active: tokio::sync::Mutex<Option<ActiveSession>>,
}

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
struct PendingSession {
    id: uuid::Uuid,
    owner: ProfileOwner,
}

/// A server account, scoped to the server that verified it. User UUIDs can
/// repeat across restored or independently seeded deployments.
#[derive(Clone)]
pub(crate) struct ProfileOwner {
    pub(crate) origin: String,
    pub(crate) connection_revision: String,
    pub(crate) user_id: uuid::Uuid,
}

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
struct ActiveSession {
    id: uuid::Uuid,
    writer: std::sync::Arc<tokio::sync::Mutex<tokio::io::WriteHalf<Box<dyn rust_pty::PtyMaster>>>>,
    cancel: Option<tokio::sync::oneshot::Sender<()>>,
    finished: tokio::sync::oneshot::Receiver<()>,
}

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
// Set after the Job Object is signalled; dropping the child still closes the
// kill-on-close handle for any remaining descendants.
struct ChildGuard(Box<dyn rust_pty::PtyChild>, bool);

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
impl Drop for ChildGuard {
    fn drop(&mut self) {
        if !self.1 {
            kill_process_tree(self.0.as_mut());
        }
    }
}

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct SessionEvent {
    session_id: String,
    kind: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    text: Option<String>,
}

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
fn emit_private_event(window: &WebviewWindow, event: SessionEvent) -> Result<(), String> {
    let detail = serde_json::to_string(&event)
        .map_err(|_| "Could not prepare private Claude sign-in output.".to_owned())?;
    window
        .eval(&format!(
            "window.dispatchEvent(new CustomEvent('{EVENT}', {{ detail: {detail} }}));"
        ))
        .map_err(|_| "Could not update the private Claude sign-in window.".to_owned())
}

/// A profile owner comes from the configured server's verified `/auth/me`
/// response, never from a UUID supplied by the remote console page.
pub(crate) async fn profile_owner(
    app: &AppHandle,
    window: &WebviewWindow,
    access_token: Option<&str>,
) -> Result<Option<ProfileOwner>, String> {
    #[cfg(all(
        feature = "claude-subscription-cli", target_os = "windows"
    ))]
    {
        let Some(access_token) = access_token else {
            return Ok(None);
        };
        if window.label() != crate::WINDOW {
            return Err("The current Desktop account could not be verified.".into());
        }
        let settings = crate::settings::current(app);
        let server = settings
            .server_url
            .ok_or("Connect the Desktop app to a server first.")?;
        let revision = settings.connection_revision;
        let page = window
            .url()
            .map_err(|_| "The current Desktop account could not be verified.")?;
        if page.origin() != server.origin() {
            return Err("The current Desktop account could not be verified.".into());
        }
        let owner = crate::device::verified_console_user_id(app, &server, &revision, access_token)
            .await?;
        let current = crate::settings::current(app);
        let page = window
            .url()
            .map_err(|_| "The Desktop connection changed. Refresh and try again.")?;
        if current.server_url.as_ref() != Some(&server)
            || current.connection_revision != revision
            || page.origin() != server.origin()
        {
            return Err("The Desktop connection changed. Refresh and try again.".into());
        }
        Ok(Some(ProfileOwner {
            origin: server.origin().ascii_serialization(),
            connection_revision: revision,
            user_id: owner,
        }))
    }
    #[cfg(not(all(feature = "claude-subscription-cli", target_os = "windows")))]
    {
        let _ = (app, window, access_token);
        Ok(None)
    }
}

/// Feature discovery returns no auth data and keeps older Desktop binaries usable.
#[tauri::command]
pub fn claude_cli_auth_enabled(window: WebviewWindow) -> bool {
    window.label() == crate::WINDOW
        && cfg!(all(feature = "claude-subscription-cli", target_os = "windows"))
}

/// Open the packaged local UI. Only a user click in the hosted console should
/// call this; the local page requires a second click before starting Claude.
#[tauri::command]
pub async fn claude_cli_auth_open(
    app: AppHandle,
    window: WebviewWindow,
    sessions: State<'_, Sessions>,
    access_token: String,
) -> Result<String, String> {
    #[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
    {
        if window.label() != crate::WINDOW {
            return Err("Claude CLI sign-in can only be opened from the main Desktop window.".into());
        }
        let owner = profile_owner(&app, &window, Some(&access_token))
            .await?
            .ok_or("Sign in to your Desktop account before connecting Claude Code.")?;
        let identity = crate::device::identity(&app)
            .map_err(|_| "Link this computer before connecting Claude Code.".to_owned())?;
        if identity.user_id != owner.user_id || identity.origin != owner.origin {
            return Err(
                "Sign in to the same Desktop account that linked this computer before connecting Claude Code."
                    .into(),
            );
        }
        crate::claude_cli_runtime::cancel_for_connection_change(&app).await?;
        let state = sessions.inner.clone();
        let _operation = state.operation.lock().await;
        stop_active(&state).await?;

        let id = uuid::Uuid::new_v4();
        *state.pending.lock().await = Some(PendingSession { id, owner });
        let auth_window = match app.get_webview_window(WINDOW) {
            Some(auth_window) => {
                if auth_window.eval("location.reload()").is_err() {
                    cancel_session(&state, Some(id)).await?;
                    return Err("Could not refresh the private Claude sign-in window.".into());
                }
                auth_window
            }
            None => {
                let built = WebviewWindowBuilder::new(&app, WINDOW, WebviewUrl::App("claude-auth.html".into()))
                    .title("Claude Code sign-in")
                    .inner_size(640.0, 520.0)
                    .min_inner_size(480.0, 360.0)
                    .resizable(true)
                    .center()
                    .build()
                    .map_err(|_| "Could not open the private Claude sign-in window.".to_owned());
                match built {
                    Ok(window) => {
                        let state_for_close = state.clone();
                        window.on_window_event(move |event| {
                            if matches!(event, tauri::WindowEvent::CloseRequested { .. }) {
                                let state = state_for_close.clone();
                                tauri::async_runtime::spawn(async move {
                                    let _operation = state.operation.lock().await;
                                    let _ = cancel_session(&state, None).await;
                                });
                            }
                        });
                        window
                    }
                    Err(error) => {
                        cancel_session(&state, Some(id)).await?;
                        return Err(error);
                    }
                }
            }
        };
        if auth_window.unminimize().is_err() || auth_window.show().is_err() || auth_window.set_focus().is_err() {
            cancel_session(&state, Some(id)).await?;
            return Err("Could not focus the private Claude sign-in window.".into());
        }
        Ok(id.to_string())
    }
    #[cfg(not(all(
        feature = "claude-subscription-cli", target_os = "windows"
    )))]
    {
        let _ = (app, window, sessions, access_token);
        Err("Claude CLI sign-in is disabled in this Desktop build.".into())
    }
}

/// The packaged page gets only its opaque session id, never the T3 auth data.
#[tauri::command]
pub async fn claude_cli_auth_pending(
    window: WebviewWindow,
    sessions: State<'_, Sessions>,
) -> Result<Option<String>, String> {
    #[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
    {
        if window.label() != WINDOW {
            return Err("Claude sign-in details are available only in the packaged Desktop window.".into());
        }
        Ok(sessions.inner.pending.lock().await.as_ref().map(|pending| pending.id.to_string()))
    }
    #[cfg(not(all(feature = "claude-subscription-cli", target_os = "windows"))) ]
    {
        let _ = (window, sessions);
        Err("Claude CLI sign-in is disabled in this Desktop build.".into())
    }
}

/// Start only Claude Code's documented interactive login command.
#[tauri::command]
pub async fn claude_cli_auth_start(
    app: AppHandle,
    window: WebviewWindow,
    sessions: State<'_, Sessions>,
    session_id: String,
) -> Result<(), String> {
    #[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
    {
        if window.label() != WINDOW {
            return Err("Claude CLI sign-in is available only in the packaged Desktop window.".into());
        }
        let id = parse_uuid(&session_id, "sign-in session")?;
        let state = sessions.inner.clone();
        let _operation = state.operation.lock().await;
        stop_active(&state).await?;
        let owner = {
            let pending = state.pending.lock().await;
            pending
                .as_ref()
                .filter(|pending| pending.id == id)
                .map(|pending| pending.owner.clone())
                .ok_or("That Claude sign-in session has expired. Close this window and try again.")?
        };
        let current = crate::settings::current(&app);
        if current.connection_revision != owner.connection_revision
            || current
                .server_url
                .as_ref()
                .map(|server| server.origin().ascii_serialization())
                .as_deref()
                != Some(owner.origin.as_str())
        {
            cancel_session(&state, Some(id)).await?;
            return Err("The Desktop connection changed. Close this window and try again.".into());
        }
        let profile = profile_dir(&app, &owner.origin, &owner.user_id)?;
        let (program, args) = claude_cli(&app)?;
        let config = pty_config(&profile, &profile, (100, 30));
        let (master, child) = rust_pty::NativePtySystem::spawn(&program, args, &config)
            .await
            .map_err(|_| "Could not start Claude Code sign-in. Check the Desktop app and try again.".to_owned())?;
        let (reader, writer) = tokio::io::split(Box::new(master) as Box<dyn rust_pty::PtyMaster>);
        let writer = std::sync::Arc::new(tokio::sync::Mutex::new(writer));
        let (cancel_tx, cancel_rx) = tokio::sync::oneshot::channel();
        let (finished_tx, finished_rx) = tokio::sync::oneshot::channel();
        *state.active.lock().await = Some(ActiveSession { id, writer, cancel: Some(cancel_tx), finished: finished_rx });
        state.pending.lock().await.take();
        tauri::async_runtime::spawn(run_session(state.clone(), window, id, reader, Box::new(child), cancel_rx, finished_tx, app));
        Ok(())
    }
    #[cfg(not(all(feature = "claude-subscription-cli", target_os = "windows"))) ]
    {
        let _ = (app, window, sessions, session_id);
        Err("Claude CLI sign-in is disabled in this Desktop build.".into())
    }
}

/// Forward one plain-text code to Claude Code; no terminal controls or tokens
/// travel through the hosted console.
#[tauri::command]
pub async fn claude_cli_auth_input(
    window: WebviewWindow,
    sessions: State<'_, Sessions>,
    session_id: String,
    text: String,
) -> Result<(), String> {
    #[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
    {
        if window.label() != WINDOW {
            return Err("Claude CLI sign-in is available only in the packaged Desktop window.".into());
        }
        let id = parse_uuid(&session_id, "sign-in session")?;
        if text.is_empty() || text.len() > 4096 || text.bytes().any(|byte| byte < b' ' || byte == 0x7f) {
            return Err("Enter a short, plain-text sign-in code.".into());
        }
        let writer = {
            let active = sessions.inner.active.lock().await;
            active
                .as_ref()
                .filter(|session| session.id == id)
                .map(|session| session.writer.clone())
                .ok_or("That Claude sign-in session is no longer active.")?
        };
        let mut writer = writer.lock().await;
        use tokio::io::AsyncWriteExt;
        writer.write_all(text.as_bytes()).await
            .map_err(|_| "Claude Code did not accept the sign-in code. Try again or cancel.".to_owned())?;
        writer.write_all(b"\r").await
            .map_err(|_| "Claude Code did not accept the sign-in code. Try again or cancel.".to_owned())
    }
    #[cfg(not(all(feature = "claude-subscription-cli", target_os = "windows"))) ]
    {
        let _ = (window, sessions, session_id, text);
        Err("Claude CLI sign-in is disabled in this Desktop build.".into())
    }
}

/// Cancel from either the main console (account switch) or local sign-in page.
#[tauri::command]
pub async fn claude_cli_auth_cancel(
    window: WebviewWindow,
    sessions: State<'_, Sessions>,
    session_id: Option<String>,
) -> Result<(), String> {
    #[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
    {
        if window.label() != crate::WINDOW && window.label() != WINDOW {
            return Err("Claude CLI sign-in can only be cancelled from its Desktop windows.".into());
        }
        let id = session_id
            .as_deref()
            .map(|value| parse_uuid(value, "sign-in session"))
            .transpose()?;
        let state = sessions.inner.clone();
        let _operation = state.operation.lock().await;
        cancel_session(&state, id).await
    }
    #[cfg(not(all(feature = "claude-subscription-cli", target_os = "windows"))) ]
    {
        let _ = (window, sessions, session_id);
        Err("Claude CLI sign-in is disabled in this Desktop build.".into())
    }
}

/// Close the local page after cancellation or completion.
#[tauri::command]
pub async fn claude_cli_auth_close(
    window: WebviewWindow,
    sessions: State<'_, Sessions>,
) -> Result<(), String> {
    #[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
    {
        if window.label() != WINDOW {
            return Err("Only the packaged Claude sign-in window can be closed this way.".into());
        }
        let state = sessions.inner.clone();
        let _operation = state.operation.lock().await;
        cancel_session(&state, None).await?;
        window.close().map_err(|_| "Could not close the Claude sign-in window.".to_owned())
    }
    #[cfg(not(all(feature = "claude-subscription-cli", target_os = "windows"))) ]
    {
        let _ = (window, sessions);
        Err("Claude CLI sign-in is disabled in this Desktop build.".into())
    }
}

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
const STOP_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(8);
#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
const OUTPUT_READ_BYTES: usize = 4096;
#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
const EVENT_CHUNK_LIMIT: usize = 4096;
#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
const PROCESS_EXIT_POLL: std::time::Duration = std::time::Duration::from_millis(250);

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
async fn stop_active(state: &SessionState) -> Result<(), String> {
    let active = state.active.lock().await.take();
    let Some(mut active) = active else { return Ok(()); };
    if let Some(cancel) = active.cancel.take() { let _ = cancel.send(()); }
    if tokio::time::timeout(STOP_TIMEOUT, &mut active.finished).await.is_err() {
        let mut current = state.active.lock().await;
        if current.is_none() { *current = Some(active); }
        return Err("Claude Code is still stopping. Wait before switching accounts.".into());
    }
    Ok(())
}

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
async fn cancel_session(state: &SessionState, expected: Option<uuid::Uuid>) -> Result<(), String> {
    {
        let mut pending = state.pending.lock().await;
        if pending.as_ref().is_some_and(|session| expected.is_none_or(|id| session.id == id)) {
            pending.take();
        }
    }
    let active = {
        let mut current = state.active.lock().await;
        if current.as_ref().is_some_and(|session| expected.is_none_or(|id| session.id == id)) {
            current.take()
        } else {
            None
        }
    };
    let Some(mut active) = active else { return Ok(()); };
    if let Some(cancel) = active.cancel.take() { let _ = cancel.send(()); }
    if tokio::time::timeout(STOP_TIMEOUT, &mut active.finished).await.is_err() {
        let mut current = state.active.lock().await;
        if current.is_none() { *current = Some(active); }
        return Err("Claude Code is still stopping. Wait before switching accounts.".into());
    }
    Ok(())
}

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
async fn run_session(
    state: std::sync::Arc<SessionState>,
    window: WebviewWindow,
    id: uuid::Uuid,
    mut reader: tokio::io::ReadHalf<Box<dyn rust_pty::PtyMaster>>,
    child: Box<dyn rust_pty::PtyChild>,
    mut cancel: tokio::sync::oneshot::Receiver<()>,
    finished: tokio::sync::oneshot::Sender<()>,
    app: AppHandle,
) {
    use tokio::io::AsyncReadExt;
    let mut child = ChildGuard(child, false);
    let session_id = id.to_string();
    let mut buffer = vec![0_u8; OUTPUT_READ_BYTES];
    let mut process_exit_poll = tokio::time::interval(PROCESS_EXIT_POLL);
    loop {
        tokio::select! {
            result = reader.read(&mut buffer) => match result {
                Ok(0) | Err(_) => break,
                Ok(size) => {
                    let text = String::from_utf8_lossy(&buffer[..size]).into_owned();
                    let event = SessionEvent { session_id: session_id.clone(), kind: "output", text: Some(text.chars().take(EVENT_CHUNK_LIMIT).collect()) };
                    if emit_private_event(&window, event).is_err() {
                        break;
                    }
                }
            },
            _ = &mut cancel => break,
            _ = process_exit_poll.tick() => match child.0.try_wait() {
                // A descendant can keep the PTY open after Claude Code exits.
                // Observe the leader independently, then terminate its whole job.
                Ok(Some(_)) | Err(_) => break,
                Ok(None) => {},
            },
        }
    }
    // The Windows Job Object belongs to the child handle, so it remains safe
    // to terminate even after the leader exits and its PID can be reused.
    let terminated = kill_process_tree(child.0.as_mut()).is_ok();
    child.1 = true;
    if terminated {
        let _ = child.0.wait().await;
    }
    // Closing the child also closes the kill-on-close job as a fallback if
    // TerminateJobObject failed or a descendant outlived the leader.
    drop(child);
    {
        let mut active = state.active.lock().await;
        if active.as_ref().is_some_and(|session| session.id == id) { active.take(); }
    }
    let _ = emit_private_event(
        &window,
        SessionEvent { session_id: session_id.clone(), kind: "exited", text: None },
    );
    if let Some(console) = app.get_webview_window(crate::WINDOW) {
        let _ = console.emit_to(EventTarget::webview_window(crate::WINDOW), FINISHED_EVENT, session_id);
    }
    let _ = finished.send(());
}

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
fn kill_process_tree(child: &mut dyn rust_pty::PtyChild) -> Result<(), String> {
    child
        .terminate_tree()
        .map_err(|_| "Could not stop the Claude sign-in process tree.".to_owned())
}

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
pub(crate) fn profile_dir(
    app: &AppHandle,
    origin: &str,
    owner: &uuid::Uuid,
) -> Result<std::path::PathBuf, String> {
    let root = app.path().app_data_dir()
        .map_err(|_| "Could not locate private Desktop app storage.".to_owned())?
        .join("claude-subscription-profiles");
    create_private_dir(&root)?;
    let server = root.join(profile_scope(origin));
    create_private_dir(&server)?;
    let profile = server.join(owner.simple().to_string());
    create_private_dir(&profile)?;
    Ok(profile)
}

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
fn profile_scope(origin: &str) -> String {
    use sha2::{Digest, Sha256};
    use std::fmt::Write;

    Sha256::digest(origin.as_bytes())
        .iter()
        .fold(String::with_capacity(64), |mut output, byte| {
            let _ = write!(&mut output, "{byte:02x}");
            output
        })
}

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
fn create_private_dir(path: &std::path::Path) -> Result<(), String> {
    use std::fs;
    fs::create_dir_all(path).map_err(|_| "Could not create private Claude CLI storage.".to_owned())?;
    let metadata = fs::symlink_metadata(path).map_err(|_| "Could not check private Claude CLI storage.".to_owned())?;
    if metadata.file_type().is_symlink() || !metadata.is_dir() {
        return Err("Claude CLI storage must be a private directory.".into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(path, fs::Permissions::from_mode(0o700))
            .map_err(|_| "Could not secure private Claude CLI storage.".to_owned())?;
    }
    Ok(())
}

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
fn claude_cli(_app: &AppHandle) -> Result<(std::path::PathBuf, Vec<&'static str>), String> {
    let program = crate::local_agents::locate("claude")
        .ok_or("Install Claude Code from Anthropic before connecting a subscription.")?;
    #[cfg(windows)]
    if program.extension().and_then(std::ffi::OsStr::to_str).is_some_and(|ext| ext.eq_ignore_ascii_case("cmd") || ext.eq_ignore_ascii_case("bat")) {
        return Err("A Windows script shim cannot be used for native sign-in. Install Claude Code from Anthropic.".into());
    }
    Ok((program, vec!["auth", "login"]))
}

#[cfg(all(feature = "claude-subscription-cli", target_os = "windows"))]
fn parse_uuid(value: &str, description: &str) -> Result<uuid::Uuid, String> {
    uuid::Uuid::parse_str(value).map_err(|_| format!("The {description} ID is invalid."))
}
