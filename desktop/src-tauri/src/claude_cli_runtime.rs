//! A private, interactive Claude Code CLI session for one Desktop conversation.
//!
//! The hosted console can ask this computer to open the local window, but it
//! never receives PTY input or output. The local Claude Code executable owns
//! browser login, credentials, session history, refresh and billing. This deliberately does
//! not use the ACP adapter or the Claude Agent SDK.

use tauri::{AppHandle, Emitter, Manager, State, WebviewWindow};
use tauri_plugin_dialog::DialogExt;

pub const WINDOW: &str = "claude-runtime";

#[derive(Default)]
pub struct Sessions {
    #[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
    inner: std::sync::Arc<SessionState>,
}

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
#[derive(Default)]
struct SessionState {
    operation: tokio::sync::Mutex<()>,
    pending: tokio::sync::Mutex<Option<PendingSession>>,
    active: tokio::sync::Mutex<Option<ActiveSession>>,
}

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
#[derive(Clone)]
struct PendingSession {
    id: uuid::Uuid,
    conversation_id: uuid::Uuid,
    owner: crate::claude_cli_auth::ProfileOwner,
    root: std::path::PathBuf,
    runtime_ready: tokio::sync::watch::Sender<bool>,
    runtime_started: tokio::sync::watch::Sender<bool>,
}

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
struct ActiveSession {
    id: uuid::Uuid,
    root: std::path::PathBuf,
    commands: tokio::sync::mpsc::Sender<RuntimeCommand>,
    cancel: Option<tokio::sync::oneshot::Sender<()>>,
    finished: tokio::sync::oneshot::Receiver<()>,
    runtime_started: tokio::sync::watch::Sender<bool>,
}

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
enum RuntimeCommand {
    Input(String),
    Resize { cols: u16, rows: u16 },
}

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
enum RuntimeTick {
    Read(std::io::Result<usize>),
    Command(Option<RuntimeCommand>),
    Cancel,
    CheckChild,
}

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
struct ChildGuard(Box<dyn rust_pty::PtyChild>);

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
impl Drop for ChildGuard {
    fn drop(&mut self) {
        kill_process_tree(self.0.as_mut());
    }
}

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
#[derive(serde::Serialize)]
#[serde(rename_all = "camelCase")]
struct SessionEvent {
    session_id: String,
    kind: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    text: Option<String>,
}

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
#[derive(serde::Serialize)]
#[serde(rename_all = "camelCase")]
struct PendingInfo {
    session_id: String,
    conversation_id: String,
    working_directory: String,
}

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
const EVENT: &str = "claude-cli-runtime";
#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
const FINISHED_EVENT: &str = "claude-cli-runtime-finished";

/// Feature discovery is available only in the main Desktop console.
#[tauri::command]
pub fn claude_cli_runtime_enabled(window: WebviewWindow) -> bool {
    window.label() == crate::WINDOW
        && cfg!(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))
}

/// Ask the native shell to open an isolated local terminal for this conversation.
#[tauri::command]
pub async fn claude_cli_runtime_open(
    app: AppHandle,
    window: WebviewWindow,
    sessions: State<'_, Sessions>,
    access_token: String,
    conversation_id: String,
    root: String,
) -> Result<String, String> {
    #[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
    {
        if window.label() != crate::WINDOW {
            return Err("Claude Code can only be opened from the main Desktop window.".into());
        }
        let owner = crate::claude_cli_auth::profile_owner(&app, &window, Some(&access_token))
            .await?
            .ok_or("Sign in to your Desktop account before opening Claude Code.")?;
        let identity = crate::device::identity(&app)
            .map_err(|_| "Link this computer before opening Claude Code.".to_owned())?;
        if identity.user_id != owner.user_id || identity.origin != owner.origin {
            return Err("Link this computer to the same account before opening Claude Code.".into());
        }
        let conversation_id = parse_uuid(&conversation_id, "conversation")?;
        if conversation_id.is_nil() {
            return Err("Open a saved conversation before starting Claude Code.".into());
        }
        let requested_root = root;
        let root = crate::local_work::granted_folder_within(
            &app,
            &requested_root,
            crate::local_work::Mode::FullAccess,
        )
        .map_err(|refusal| refusal.message)?;

        let (answered, answer) = tokio::sync::oneshot::channel();
        app.dialog()
            .message(format!(
                "Claude Code will run interactively on this computer in {} with your local account permissions. It can access files, commands and network available to your account, beyond this folder. AgenticOS cannot apply server-side workspace, approval, budget or output policies to this process. Claude Code keeps its session and credentials in a private Desktop profile. Continue?",
                root.display()
            ))
            .title("Open a private Claude Code session")
            .kind(tauri_plugin_dialog::MessageDialogKind::Warning)
            .buttons(tauri_plugin_dialog::MessageDialogButtons::OkCancelCustom(
                "Open Claude Code".into(),
                "Cancel".into(),
            ))
            .show(move |allowed| {
                let _ = answered.send(allowed);
            });
        if !answer.await.unwrap_or(false) {
            return Err("Claude Code was not started.".into());
        }

        let current = crate::settings::current(&app);
        if current.connection_revision != owner.connection_revision
            || current.server_url.as_ref().map(|server| server.origin().ascii_serialization()).as_deref()
                != Some(owner.origin.as_str())
        {
            return Err("The Desktop connection changed. Open Claude Code again.".into());
        }
        crate::claude_cli_auth::cancel_for_connection_change(&app).await?;
        let canonical_root = root.to_string_lossy().into_owned();
        let root = crate::local_work::granted_folder_within(
            &app,
            &canonical_root,
            crate::local_work::Mode::FullAccess,
        )
        .map_err(|refusal| refusal.message)?;

        let state = sessions.inner.clone();
        let _operation = state.operation.lock().await;
        stop_active(&state).await?;
        state.pending.lock().await.take();
        let (runtime_ready, _) = tokio::sync::watch::channel(false);
        let (runtime_started, _) = tokio::sync::watch::channel(false);
        let pending = PendingSession {
            id: uuid::Uuid::new_v4(),
            conversation_id,
            owner,
            root,
            runtime_ready,
            runtime_started,
        };
        let id = pending.id;
        *state.pending.lock().await = Some(pending);

        let runtime_window = match app.get_webview_window(WINDOW) {
            Some(runtime_window) => {
                if runtime_window.eval("location.reload()").is_err() {
                    cancel_session(&state, Some(id)).await?;
                    return Err("Could not refresh the private Claude Code window.".into());
                }
                runtime_window
            }
            None => {
                let state_for_close = state.clone();
                let built = tauri::WebviewWindowBuilder::new(
                    &app,
                    WINDOW,
                    tauri::WebviewUrl::App("claude-runtime.html".into()),
                )
                .title("Claude Code")
                .inner_size(1100.0, 780.0)
                .min_inner_size(640.0, 480.0)
                .resizable(true)
                .center()
                .on_window_event(move |event| {
                    if matches!(event, tauri::WindowEvent::CloseRequested { .. }) {
                        let state = state_for_close.clone();
                        tauri::async_runtime::spawn(async move {
                            let _operation = state.operation.lock().await;
                            let _ = cancel_session(&state, None).await;
                        });
                    }
                })
                .build()
                .map_err(|_| "Could not open the private Claude Code window.".to_owned());
                match built {
                    Ok(window) => window,
                    Err(error) => {
                        cancel_session(&state, Some(id)).await?;
                        return Err(error);
                    }
                }
            }
        };
        if runtime_window.unminimize().is_err()
            || runtime_window.show().is_err()
            || runtime_window.set_focus().is_err()
        {
            cancel_session(&state, Some(id)).await?;
            return Err("Could not focus the private Claude Code window.".into());
        }
        Ok(id.to_string())
    }
    #[cfg(not(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))) ]
    {
        let _ = (app, window, sessions, access_token, conversation_id, root);
        Err("The private Claude Code runtime is disabled in this Desktop build.".into())
    }
}

/// The packaged local page gets only its opaque session and folder context.
#[tauri::command]
pub async fn claude_cli_runtime_pending(
    window: WebviewWindow,
    sessions: State<'_, Sessions>,
) -> Result<Option<serde_json::Value>, String> {
    #[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
    {
        if window.label() != WINDOW {
            return Err("Claude Code session details are available only in the packaged Desktop window.".into());
        }
        Ok(sessions
            .inner
            .pending
            .lock()
            .await
            .as_ref()
            .map(|pending| {
                serde_json::to_value(PendingInfo {
                    session_id: pending.id.to_string(),
                    conversation_id: pending.conversation_id.to_string(),
                    working_directory: pending.root.display().to_string(),
                })
                .expect("the local session fields serialize")
            }))
    }
    #[cfg(not(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))) ]
    {
        let _ = (window, sessions);
        Err("The private Claude Code runtime is disabled in this Desktop build.".into())
    }
}

/// The packaged terminal announces that its output listener is ready, then
/// waits. Only the main window may start the CLI after it rechecks the current
/// conversation and folder.
#[tauri::command]
pub async fn claude_cli_runtime_start(
    app: AppHandle,
    window: WebviewWindow,
    sessions: State<'_, Sessions>,
    session_id: String,
    conversation_id: Option<String>,
    root: Option<String>,
) -> Result<(), String> {
    #[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
    {
        let id = parse_uuid(&session_id, "session")?;
        let state = sessions.inner.clone();

        // The local page invokes this only after installing its output listener.
        // It cannot supply a root or conversation and never launches a process.
        if window.label() == WINDOW {
            if conversation_id.is_some() || root.is_some() {
                return Err("The private terminal cannot authorize its own Claude Code start.".into());
            }
            let mut started = {
                let pending = state.pending.lock().await;
                let pending = pending
                    .as_ref()
                    .filter(|pending| pending.id == id)
                    .ok_or("That Claude Code session has expired. Close this window and try again.")?;
                pending.runtime_ready.send_replace(true);
                pending.runtime_started.subscribe()
            };
            if !*started.borrow() {
                tokio::time::timeout(std::time::Duration::from_secs(60), started.changed())
                    .await
                    .map_err(|_| "The main Desktop window did not start this Claude Code session in time.".to_owned())?
                    .map_err(|_| "That Claude Code session was cancelled before it started.".to_owned())?;
            }
            if !*started.borrow() {
                return Err("That Claude Code session was cancelled before it started.".into());
            }
            return Ok(());
        }

        if window.label() != crate::WINDOW {
            return Err("Claude Code can only be started from the main Desktop window.".into());
        }
        let conversation_id = parse_uuid(
            conversation_id.as_deref().ok_or("The selected conversation is required to start Claude Code.")?,
            "conversation",
        )?;
        let requested_root = root.as_deref().ok_or("The selected folder is required to start Claude Code.")?;
        let root = crate::local_work::granted_folder_within(
            &app,
            requested_root,
            crate::local_work::Mode::FullAccess,
        )
        .map_err(|refusal| refusal.message)?;
        let expected_root = root.clone();

        // Do not hold the operation lock while waiting for the local webview: a
        // folder change or close must be able to cancel the pending session.
        let mut ready = {
            let pending = state
                .pending
                .lock()
                .await
                .as_ref()
                .filter(|pending| pending.id == id)
                .cloned()
                .ok_or("That Claude Code session has expired. Close this window and try again.")?;
            ensure_current(&app, &pending.owner)?;
            if pending.conversation_id != conversation_id || pending.root != expected_root {
                return Err("The selected conversation or folder changed. Open Claude Code again.".into());
            }
            pending.runtime_ready.subscribe()
        };
        if !*ready.borrow() {
            tokio::time::timeout(std::time::Duration::from_secs(60), ready.changed())
                .await
                .map_err(|_| "The private Claude Code window did not finish loading in time.".to_owned())?
                .map_err(|_| "That Claude Code session was cancelled before it started.".to_owned())?;
        }
        if !*ready.borrow() {
            return Err("The private Claude Code window is not ready.".into());
        }

        let _operation = state.operation.lock().await;
        let pending = state
            .pending
            .lock()
            .await
            .as_ref()
            .filter(|pending| pending.id == id)
            .cloned()
            .ok_or("That Claude Code session has expired. Close this window and try again.")?;
        ensure_current(&app, &pending.owner)?;
        if pending.conversation_id != conversation_id || pending.root != root {
            return Err("The selected conversation or folder changed. Open Claude Code again.".into());
        }
        if !*pending.runtime_ready.borrow() || *pending.runtime_started.borrow() {
            return Err("That Claude Code session is no longer waiting to start.".into());
        }
        let root = crate::local_work::granted_folder_within(
            &app,
            requested_root,
            crate::local_work::Mode::FullAccess,
        )
        .map_err(|refusal| refusal.message)?;
        if root != pending.root || root != expected_root {
            return Err("The selected folder changed. Open Claude Code again.".into());
        }
        let runtime_window = app
            .get_webview_window(WINDOW)
            .ok_or("The private Claude Code window was closed before startup.")?;
        let profile = crate::claude_cli_auth::profile_dir(
            &app,
            &pending.owner.origin,
            &pending.owner.user_id,
        )?;
        let program = crate::local_agents::locate("claude")
            .ok_or("Install Claude Code from Anthropic, then refresh Desktop settings.")?;
        #[cfg(windows)]
        if program.extension().and_then(std::ffi::OsStr::to_str).is_some_and(|ext| {
            ext.eq_ignore_ascii_case("cmd") || ext.eq_ignore_ascii_case("bat")
        }) {
            return Err("A Windows script shim cannot be used for a private Claude Code session.".into());
        }
        let conversation_id = pending.conversation_id.to_string();
        let args = vec!["--session-id", conversation_id.as_str()];
        let mut config = rust_pty::PtyConfig::builder()
            .working_directory(&root)
            .env("CLAUDE_CONFIG_DIR", profile.as_os_str().to_os_string())
            .env("TERM", "xterm-256color")
            .new_session(true)
            .window_size(120, 40);
        for key in crate::claude_cli_auth::AUTH_ENV_VARS_TO_REMOVE {
            config = config.env_remove(*key);
        }
        let config = config.build();
        let (master, child) = rust_pty::NativePtySystem::spawn(&program, args.as_slice(), &config)
            .await
            .map_err(|_| "Could not start Claude Code. Check that the executable you trust is installed.".to_owned())?;
        let master = Box::new(master) as Box<dyn rust_pty::PtyMaster>;
        let (commands_tx, commands_rx) = tokio::sync::mpsc::channel(32);
        let (cancel_tx, cancel_rx) = tokio::sync::oneshot::channel();
        let (finished_tx, finished_rx) = tokio::sync::oneshot::channel();
        *state.active.lock().await = Some(ActiveSession {
            id,
            root,
            commands: commands_tx,
            cancel: Some(cancel_tx),
            finished: finished_rx,
            runtime_started: pending.runtime_started.clone(),
        });
        pending.runtime_started.send_replace(true);
        state.pending.lock().await.take();
        tauri::async_runtime::spawn(run_session(
            state,
            runtime_window,
            id,
            master,
            Box::new(child),
            cancel_rx,
            finished_tx,
            app,
            commands_rx,
        ));
        Ok(())
    }
    #[cfg(not(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))) ]
    {
        let _ = (app, window, sessions, session_id, conversation_id, root);
        Err("The private Claude Code runtime is disabled in this Desktop build.".into())
    }
}

/// Forward bounded raw terminal input from the local xterm view only.
#[tauri::command]
pub async fn claude_cli_runtime_input(
    window: WebviewWindow,
    sessions: State<'_, Sessions>,
    session_id: String,
    data: String,
) -> Result<(), String> {
    #[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
    {
        if window.label() != WINDOW {
            return Err("Terminal input is available only in the packaged Desktop window.".into());
        }
        let id = parse_uuid(&session_id, "session")?;
        if data.is_empty() || data.len() > 16 * 1024 || data.contains('\0') {
            return Err("Terminal input is too large or invalid.".into());
        }
        let commands = {
            let active = sessions.inner.active.lock().await;
            active
                .as_ref()
                .filter(|session| session.id == id && *session.runtime_started.borrow())
                .map(|session| session.commands.clone())
                .ok_or("That Claude Code session is no longer active.")?
        };
        commands
            .send(RuntimeCommand::Input(data))
            .await
            .map_err(|_| "Claude Code did not accept terminal input. Cancel and restart the session.".to_owned())
    }
    #[cfg(not(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))) ]
    {
        let _ = (window, sessions, session_id, data);
        Err("The private Claude Code runtime is disabled in this Desktop build.".into())
    }
}

/// Keep the native PTY dimensions aligned with the private xterm view.
#[tauri::command]
pub async fn claude_cli_runtime_resize(
    window: WebviewWindow,
    sessions: State<'_, Sessions>,
    session_id: String,
    cols: u16,
    rows: u16,
) -> Result<(), String> {
    #[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
    {
        if window.label() != WINDOW {
            return Err("Terminal resizing is available only in the packaged Desktop window.".into());
        }
        let id = parse_uuid(&session_id, "session")?;
        if !(2..=400).contains(&cols) || !(2..=200).contains(&rows) {
            return Err("Terminal dimensions are outside the supported range.".into());
        }
        let commands = {
            let active = sessions.inner.active.lock().await;
            active
                .as_ref()
                .filter(|session| session.id == id && *session.runtime_started.borrow())
                .map(|session| session.commands.clone())
                .ok_or("That Claude Code session is no longer active.")?
        };
        commands
            .send(RuntimeCommand::Resize { cols, rows })
            .await
            .map_err(|_| "Claude Code could not resize its terminal.".to_owned())
    }
    #[cfg(not(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios")))))]
    {
        let _ = (window, sessions, session_id, cols, rows);
        Err("The private Claude Code runtime is disabled in this Desktop build.".into())
    }
}

/// Cancel from the main console during sign-out/account changes or from the local page.
#[tauri::command]
pub async fn claude_cli_runtime_cancel(
    window: WebviewWindow,
    sessions: State<'_, Sessions>,
    session_id: Option<String>,
) -> Result<(), String> {
    #[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
    {
        if window.label() != crate::WINDOW && window.label() != WINDOW {
            return Err("Claude Code can only be cancelled from its Desktop windows.".into());
        }
        let id = session_id
            .as_deref()
            .map(|value| parse_uuid(value, "session"))
            .transpose()?;
        let state = sessions.inner.clone();
        let _operation = state.operation.lock().await;
        cancel_session(&state, id).await
    }
    #[cfg(not(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))) ]
    {
        let _ = (window, sessions, session_id);
        Err("The private Claude Code runtime is disabled in this Desktop build.".into())
    }
}

#[tauri::command]
pub async fn claude_cli_runtime_close(
    window: WebviewWindow,
    sessions: State<'_, Sessions>,
) -> Result<(), String> {
    #[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
    {
        if window.label() != WINDOW {
            return Err("Only the packaged Claude Code window can be closed this way.".into());
        }
        let state = sessions.inner.clone();
        let _operation = state.operation.lock().await;
        cancel_session(&state, None).await?;
        window.close().map_err(|_| "Could not close the Claude Code window.".to_owned())
    }
    #[cfg(not(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))) ]
    {
        let _ = (window, sessions);
        Err("The private Claude Code runtime is disabled in this Desktop build.".into())
    }
}

/// Stop the child and close its local window before the server/account changes.
pub(crate) async fn cancel_for_connection_change(app: &AppHandle) -> Result<(), String> {
    #[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
    {
        let state = app.state::<Sessions>().inner.clone();
        let _operation = state.operation.lock().await;
        cancel_session(&state, None).await?;
        if let Some(window) = app.get_webview_window(WINDOW) {
            window.close().map_err(|_| "Could not close the private Claude Code window.".to_owned())?;
        }
    }
    #[cfg(not(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))) ]
    let _ = app;
    Ok(())
}

pub(crate) async fn close_for_folder(app: &AppHandle, folder: &str) -> Result<(), String> {
    #[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
    {
        let root = std::fs::canonicalize(folder).unwrap_or_else(|_| std::path::PathBuf::from(folder));
        let state = app.state::<Sessions>().inner.clone();
        let _operation = state.operation.lock().await;
        let pending_id = state
            .pending
            .lock()
            .await
            .as_ref()
            .filter(|pending| pending.root.starts_with(&root))
            .map(|pending| pending.id);
        let active_id = state
            .active
            .lock()
            .await
            .as_ref()
            .filter(|active| active.root.starts_with(&root))
            .map(|active| active.id);
        if let Some(id) = pending_id.or(active_id) {
            cancel_session(&state, Some(id)).await?;
            if let Some(window) = app.get_webview_window(WINDOW) {
                window.close().map_err(|_| "Could not close the private Claude Code window.".to_owned())?;
            }
        }
    }
    #[cfg(not(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))) ]
    let _ = (app, folder);
    Ok(())
}

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
const STOP_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(8);
#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
const OUTPUT_READ_BYTES: usize = 4096;
#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
const EVENT_CHUNK_LIMIT: usize = 16 * 1024;

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
async fn stop_active(state: &SessionState) -> Result<(), String> {
    cancel_session(state, None).await
}

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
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

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
async fn run_session(
    state: std::sync::Arc<SessionState>,
    window: WebviewWindow,
    id: uuid::Uuid,
    mut master: Box<dyn rust_pty::PtyMaster>,
    child: Box<dyn rust_pty::PtyChild>,
    mut cancel: tokio::sync::oneshot::Receiver<()>,
    finished: tokio::sync::oneshot::Sender<()>,
    app: AppHandle,
    mut commands: tokio::sync::mpsc::Receiver<RuntimeCommand>,
) {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    let mut child = ChildGuard(child);
    let session_id = id.to_string();
    let mut buffer = vec![0_u8; OUTPUT_READ_BYTES];
    let mut carry = Vec::new();
    let mut child_exited = false;
    let mut stop_child = false;
    loop {
        // Drop the read future before mutating this same PTY master to avoid
        // holding the reader's mutable borrow across input or resize handling.
        let tick = tokio::select! {
            result = master.read(&mut buffer) => RuntimeTick::Read(result),
            command = commands.recv() => RuntimeTick::Command(command),
            _ = &mut cancel => RuntimeTick::Cancel,
            _ = tokio::time::sleep(std::time::Duration::from_millis(150)), if !child_exited => RuntimeTick::CheckChild,
        };
        match tick {
            RuntimeTick::Read(result) => match result {
                Ok(0) | Err(_) => break,
                Ok(size) => {
                    carry.extend_from_slice(&buffer[..size]);
                    let text = match std::str::from_utf8(&carry) {
                        Ok(text) => {
                            let text = text.to_owned();
                            carry.clear();
                            text
                        }
                        Err(error) if error.error_len().is_none() => {
                            let valid = error.valid_up_to();
                            let text = String::from_utf8_lossy(&carry[..valid]).into_owned();
                            carry.drain(..valid);
                            text
                        }
                        Err(_) => {
                            let text = String::from_utf8_lossy(&carry).into_owned();
                            carry.clear();
                            text
                        }
                    };
                    if !text.is_empty() {
                        let event = SessionEvent { session_id: session_id.clone(), kind: "output", text: Some(text.chars().take(EVENT_CHUNK_LIMIT).collect()) };
                        if window.emit_to(tauri::EventTarget::webview_window(WINDOW), EVENT, event).is_err() {
                            stop_child = true;
                            break;
                        }
                    }
                }
            },
            RuntimeTick::Command(command) => match command {
                Some(RuntimeCommand::Input(data)) => {
                    if master.write_all(data.as_bytes()).await.is_err() {
                        stop_child = true;
                        break;
                    }
                }
                Some(RuntimeCommand::Resize { cols, rows }) => {
                    if master.resize(rust_pty::WindowSize::new(cols, rows)).is_err() {
                        stop_child = true;
                        break;
                    }
                }
                None => { stop_child = true; break; }
            },
            RuntimeTick::Cancel => { stop_child = true; break; }
            RuntimeTick::CheckChild => {
                match child.0.try_wait() {
                    Ok(Some(_)) => child_exited = true,
                    Ok(None) => {},
                    Err(_) => { stop_child = true; break; }
                }
            }
        }
        if child_exited { break; }
    }
    if stop_child || child.0.is_running() { kill_process_tree(child.0.as_mut()); }
    let _ = child.0.wait().await;
    {
        let mut active = state.active.lock().await;
        if active.as_ref().is_some_and(|session| session.id == id) { active.take(); }
    }
    let _ = window.emit_to(
        tauri::EventTarget::webview_window(WINDOW),
        EVENT,
        SessionEvent { session_id: session_id.clone(), kind: "exited", text: None },
    );
    let _ = window.emit_to(
        tauri::EventTarget::webview_window(crate::WINDOW),
        FINISHED_EVENT,
        session_id,
    );
    let _ = finished.send(());
    let _ = app;
}

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
fn kill_process_tree(child: &mut dyn rust_pty::PtyChild) {
    if !child.is_running() { return; }
    let pid = child.pid();
    #[cfg(unix)]
    if let Ok(pgid) = i32::try_from(pid) {
        if pgid > 0 {
            unsafe { libc::kill(-pgid, libc::SIGKILL) };
        }
    }
    #[cfg(windows)]
    {
        let _ = std::process::Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .status();
    }
    let _ = child.kill();
}

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
fn ensure_current(app: &AppHandle, owner: &crate::claude_cli_auth::ProfileOwner) -> Result<(), String> {
    let settings = crate::settings::current(app);
    let origin = settings
        .server_url
        .as_ref()
        .map(|server| server.origin().ascii_serialization());
    if settings.connection_revision != owner.connection_revision || origin.as_deref() != Some(owner.origin.as_str()) {
        return Err("The Desktop connection changed. Open Claude Code again.".into());
    }
    let identity = crate::device::identity(app)
        .map_err(|_| "Link this computer before opening Claude Code.".to_owned())?;
    if identity.origin != owner.origin || identity.user_id != owner.user_id {
        return Err("Link this computer to the same account before opening Claude Code.".into());
    }
    Ok(())
}

#[cfg(all(feature = "claude-subscription-cli", not(any(target_os = "android", target_os = "ios"))))]
fn parse_uuid(value: &str, description: &str) -> Result<uuid::Uuid, String> {
    uuid::Uuid::parse_str(value).map_err(|_| format!("The {description} ID is invalid."))
}
