//! Windows child process management for `ConPTY`.
//!
//! This module provides child process spawning and management for Windows
//! `ConPTY` sessions, including Job Object integration for process lifetime management.

use std::ffi::OsStr;
use std::future::Future;
use std::os::windows::ffi::OsStrExt;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle, RawHandle};
use std::pin::Pin;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::{io, ptr};

use windows_sys::Win32::Foundation::{DUPLICATE_SAME_ACCESS, DuplicateHandle, HANDLE};
use windows_sys::Win32::System::Console::HPCON;
use windows_sys::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
    SetInformationJobObject, TerminateJobObject,
};
use windows_sys::Win32::System::Threading::{
    CREATE_SUSPENDED, CREATE_UNICODE_ENVIRONMENT, CreateProcessW, DeleteProcThreadAttributeList,
    EXTENDED_STARTUPINFO_PRESENT, GetCurrentProcess,
    GetExitCodeProcess, INFINITE, InitializeProcThreadAttributeList,
    PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE, PROCESS_INFORMATION, STARTF_USESTDHANDLES, STARTUPINFOEXW,
    ResumeThread, TerminateProcess, UpdateProcThreadAttribute, WaitForSingleObject,
};

/// Windows BOOL type (i32 in windows-sys 0.61+)
// Deliberately mirrors the Win32 spelling; renaming it to `Bool` would obscure
// which platform type these FFI signatures are modelling.
#[allow(clippy::upper_case_acronyms)]
type BOOL = i32;
/// Windows FALSE constant
const FALSE: BOOL = 0;
/// Windows TRUE constant (not currently used but kept for completeness)
#[allow(dead_code)]
const TRUE: BOOL = 1;
/// Wait result when object is signaled (value 0)
const WAIT_OBJECT_0: u32 = 0;
/// Wait result when an object did not become signaled before the timeout.
const WAIT_TIMEOUT: u32 = 258;

use crate::config::{PtyConfig, PtySignal};
use crate::error::{PtyError, Result};
use crate::traits::{ExitStatus, PtyChild};

/// Windows child process handle with Job Object support.
#[derive(Debug)]
pub struct WindowsPtyChild {
    /// The process handle.
    process: OwnedHandle,
    /// The process ID.
    pid: u32,
    /// The sole handle to our non-inheritable kill-on-close job.
    job: OwnedHandle,
    /// Whether the process is still running.
    running: Arc<AtomicBool>,
    /// Cached exit status.
    exit_status: Option<ExitStatus>,
}

impl WindowsPtyChild {
    /// Create a new child process handle.
    #[must_use]
    fn new(process: OwnedHandle, pid: u32, job: OwnedHandle) -> Self {
        Self {
            process,
            pid,
            job,
            running: Arc::new(AtomicBool::new(true)),
            exit_status: None,
        }
    }

    /// Get the process ID.
    #[must_use]
    pub const fn pid(&self) -> u32 {
        self.pid
    }

    /// Check if the process is still running.
    ///
    /// This performs a non-blocking peek at the process handle rather than
    /// relying solely on the cached `running` flag, so it reports the truth
    /// immediately after the child exits — even before the exit watcher thread
    /// (or an explicit `wait`/`try_wait`) has had a chance to observe it.
    #[must_use]
    pub fn is_running(&self) -> bool {
        if !self.running.load(Ordering::SeqCst) {
            return false;
        }

        let handle = self.process.as_raw_handle() as HANDLE;
        // SAFETY: handle is a valid process handle owned by self. A zero timeout
        // makes this a non-blocking state query.
        let signaled = unsafe { WaitForSingleObject(handle, 0) } == WAIT_OBJECT_0;
        if signaled {
            self.running.store(false, Ordering::SeqCst);
        }
        !signaled
    }

    /// Duplicate the process handle into a new owned handle.
    ///
    /// Used to hand a process handle to the exit-watcher thread so it can
    /// outlive (or run independently of) this `WindowsPtyChild` without racing
    /// on the original handle's ownership.
    pub fn duplicate_process_handle(&self) -> Result<OwnedHandle> {
        let mut dup: HANDLE = ptr::null_mut();
        // SAFETY: source and target process handles come from GetCurrentProcess
        // (pseudo-handles, always valid), the source handle is owned by self,
        // and `dup` is a valid out-pointer.
        let ok = unsafe {
            DuplicateHandle(
                GetCurrentProcess(),
                self.process.as_raw_handle() as HANDLE,
                GetCurrentProcess(),
                &raw mut dup,
                0,
                FALSE,
                DUPLICATE_SAME_ACCESS,
            )
        };
        if ok == FALSE {
            return Err(PtyError::Spawn(io::Error::last_os_error()));
        }
        // SAFETY: DuplicateHandle succeeded, so `dup` is a fresh owned handle.
        Ok(unsafe { OwnedHandle::from_raw_handle(dup as RawHandle) })
    }

    /// Wait for the child process to exit.
    pub async fn wait(&mut self) -> Result<ExitStatus> {
        if let Some(status) = self.exit_status {
            return Ok(status);
        }

        // Cast to usize to make it Send (raw pointers are not Send)
        let handle_val = self.process.as_raw_handle() as usize;

        // Wait in a blocking task
        let exit_code = tokio::task::spawn_blocking(move || {
            let handle = handle_val as HANDLE;
            // SAFETY: handle is valid
            let wait_result = unsafe { WaitForSingleObject(handle, INFINITE) };
            if wait_result != WAIT_OBJECT_0 {
                return Err(io::Error::last_os_error());
            }

            let mut exit_code: u32 = 0;
            // SAFETY: handle is valid and exit_code is a valid pointer
            if unsafe { GetExitCodeProcess(handle, &raw mut exit_code) } == FALSE {
                return Err(io::Error::last_os_error());
            }

            Ok(exit_code)
        })
        .await
        .map_err(|e| PtyError::Wait(io::Error::other(e)))?
        .map_err(PtyError::Wait)?;

        let status = ExitStatus::Terminated(exit_code);
        self.exit_status = Some(status);
        self.running.store(false, Ordering::SeqCst);

        Ok(status)
    }

    /// Try to get the exit status without blocking.
    pub fn try_wait(&mut self) -> Result<Option<ExitStatus>> {
        if let Some(status) = self.exit_status {
            return Ok(Some(status));
        }

        let handle = self.process.as_raw_handle() as HANDLE;

        // SAFETY: handle is valid
        let wait_result = unsafe { WaitForSingleObject(handle, 0) };

        if wait_result == WAIT_OBJECT_0 {
            let mut exit_code: u32 = 0;
            // SAFETY: handle is valid
            if unsafe { GetExitCodeProcess(handle, &raw mut exit_code) } == FALSE {
                return Err(PtyError::Wait(io::Error::last_os_error()));
            }

            let status = ExitStatus::Terminated(exit_code);
            self.exit_status = Some(status);
            self.running.store(false, Ordering::SeqCst);

            Ok(Some(status))
        } else if wait_result == WAIT_TIMEOUT {
            Ok(None)
        } else {
            Err(PtyError::Wait(io::Error::last_os_error()))
        }
    }

    /// Send a signal to the child process.
    ///
    /// On Windows, most signals are emulated or not supported.
    pub fn signal(&self, signal: PtySignal) -> Result<()> {
        use windows_sys::Win32::System::Console::{
            CTRL_BREAK_EVENT, CTRL_C_EVENT, GenerateConsoleCtrlEvent,
        };

        match signal {
            PtySignal::Interrupt => {
                // SAFETY: pid is valid
                if unsafe { GenerateConsoleCtrlEvent(CTRL_C_EVENT, self.pid) } == FALSE {
                    Err(PtyError::Signal(io::Error::last_os_error()))
                } else {
                    Ok(())
                }
            }
            PtySignal::Quit => {
                // SAFETY: pid is valid
                if unsafe { GenerateConsoleCtrlEvent(CTRL_BREAK_EVENT, self.pid) } == FALSE {
                    Err(PtyError::Signal(io::Error::last_os_error()))
                } else {
                    Ok(())
                }
            }
            PtySignal::Terminate | PtySignal::Kill | PtySignal::Hangup => {
                // Terminate the process (Windows equivalent of SIGTERM/SIGKILL)
                self.terminate_tree()
            }
            PtySignal::WindowChange => {
                // Window changes are handled via ConPTY resize
                Ok(())
            }
        }
    }

    /// Terminate the owned job even if the primary process has exited.
    pub fn terminate_tree(&self) -> Result<()> {
        // SAFETY: the job handle remains owned by this child across wait/try_wait.
        if unsafe { TerminateJobObject(self.job.as_raw_handle(), 1) } == FALSE {
            return Err(PtyError::Signal(io::Error::last_os_error()));
        }
        Ok(())
    }

    /// Kill the child process.
    pub fn kill(&mut self) -> Result<()> {
        self.terminate_tree()?;
        self.running.store(false, Ordering::SeqCst);
        Ok(())
    }
}

impl PtyChild for WindowsPtyChild {
    fn pid(&self) -> u32 {
        Self::pid(self)
    }

    fn is_running(&self) -> bool {
        Self::is_running(self)
    }

    fn wait(&mut self) -> Pin<Box<dyn Future<Output = Result<ExitStatus>> + Send + '_>> {
        Box::pin(Self::wait(self))
    }

    fn try_wait(&mut self) -> Result<Option<ExitStatus>> {
        Self::try_wait(self)
    }

    fn signal(&self, signal: PtySignal) -> Result<()> {
        Self::signal(self, signal)
    }

    fn kill(&mut self) -> Result<()> {
        Self::kill(self)
    }

    fn terminate_tree(&self) -> Result<()> {
        Self::terminate_tree(self)
    }
}

/// Spawn a child process attached to a `ConPTY`.
pub fn spawn_child<S, I>(
    hpc: HPCON,
    program: S,
    args: I,
    config: &PtyConfig,
) -> Result<WindowsPtyChild>
where
    S: AsRef<OsStr>,
    I: IntoIterator,
    I::Item: AsRef<OsStr>,
{
    let (child, thread) = spawn_suspended(hpc, program, args, config)?;
    child.start(thread, Ok(()))
}

/// Return only after the suspended process belongs to its configured job.
pub(super) fn spawn_suspended<S, I>(
    hpc: HPCON,
    program: S,
    args: I,
    config: &PtyConfig,
) -> Result<(WindowsPtyChild, OwnedHandle)>
where
    S: AsRef<OsStr>,
    I: IntoIterator,
    I::Item: AsRef<OsStr>,
{
    // Build command line with proper escaping
    // The program name is escaped the same way as arguments
    let mut cmdline = escape_argument(program.as_ref());
    for arg in args {
        cmdline.push(u16::from(b' '));
        cmdline.extend(escape_argument(arg.as_ref()));
    }
    cmdline.push(0); // Null terminator

    // Build environment block
    let env_block = build_environment_block(&config.effective_env());

    // Working directory
    let working_dir = config.working_directory.as_ref().map(|p| {
        let mut w = to_wide_string(p.as_os_str());
        w.push(0);
        w
    });

    // Create job object for process management
    let job = create_job_object()?;

    // Set up startup info with pseudo console
    let (startup_info, _attr_list) = create_startup_info(hpc)?;

    // SAFETY: PROCESS_INFORMATION is plain-old-data; all-zero is a valid
    // (uninitialized) state that CreateProcessW will overwrite on success.
    let mut process_info: PROCESS_INFORMATION = unsafe { std::mem::zeroed() };

    // SAFETY: All pointers are valid and properly initialized
    let result = unsafe {
        CreateProcessW(
            ptr::null(),
            cmdline.as_mut_ptr(),
            ptr::null(),
            ptr::null(),
            FALSE,
            EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | CREATE_SUSPENDED,
            if env_block.is_empty() {
                ptr::null()
            } else {
                env_block.as_ptr().cast()
            },
            working_dir
                .as_ref()
                .map_or(ptr::null(), std::vec::Vec::as_ptr),
            &raw const startup_info.StartupInfo,
            &raw mut process_info,
        )
    };

    if result == FALSE {
        return Err(PtyError::Spawn(io::Error::last_os_error()));
    }

    // SAFETY: CreateProcessW returned two distinct, owned handles on success.
    let process = unsafe { OwnedHandle::from_raw_handle(process_info.hProcess) };
    let thread = unsafe { OwnedHandle::from_raw_handle(process_info.hThread) };

    // SAFETY: both handles are live, and the primary thread is still suspended.
    if unsafe { AssignProcessToJobObject(job.as_raw_handle(), process.as_raw_handle()) } == FALSE {
        let cause = PtyError::Spawn(io::Error::last_os_error());
        return Err(abort_suspended(&process, cause));
    }

    Ok((
        WindowsPtyChild::new(process, process_info.dwProcessId, job),
        thread,
    ))
}

impl WindowsPtyChild {
    /// Complete all fallible session setup before allowing the first instruction to run.
    pub(super) fn start(self, thread: OwnedHandle, setup: Result<()>) -> Result<Self> {
        if let Err(cause) = setup {
            return Err(abort_suspended(&self.process, cause));
        }
        // SAFETY: the thread belongs to this job member and has not been resumed.
        let previous_count = unsafe { ResumeThread(thread.as_raw_handle()) };
        if previous_count != 1 {
            let error = if previous_count == u32::MAX {
                io::Error::last_os_error()
            } else {
                io::Error::other(format!(
                    "unexpected primary thread suspend count {previous_count}"
                ))
            };
            return Err(abort_suspended(&self.process, PtyError::Spawn(error)));
        }
        Ok(self)
    }
}

/// Assignment can fail before the job owns the child. Terminate by the original
/// process handle and wait for the kernel to signal exit before closing it.
fn abort_suspended(process: &OwnedHandle, cause: PtyError) -> PtyError {
    let handle = process.as_raw_handle();
    // SAFETY: CreateProcessW supplied this process handle with terminate/synchronize access.
    let terminated = unsafe { TerminateProcess(handle, 1) } != FALSE;
    let termination_error = (!terminated).then(io::Error::last_os_error);
    // Do not return from setup while a process that missed job assignment is
    // still alive. On the rare TerminateProcess failure, wait for an external
    // termination rather than release a suspended, uncontained process.
    if unsafe { WaitForSingleObject(handle, INFINITE) } != WAIT_OBJECT_0 {
        let wait_error = io::Error::last_os_error();
        let detail = termination_error
            .map(|error| format!("; terminating suspended child failed: {error}"))
            .unwrap_or_default();
        return PtyError::Spawn(io::Error::other(format!(
            "{cause}{detail}; waiting for suspended child termination failed: {wait_error}"
        )));
    }
    cause
}

/// Convert an `OsStr` to a wide string (UTF-16).
fn to_wide_string(s: &OsStr) -> Vec<u16> {
    s.encode_wide().collect()
}

/// Escape a command-line argument for Windows.
///
/// This implements proper Windows command-line escaping according to the
/// Microsoft C/C++ argument parsing rules:
/// - Arguments containing spaces, tabs, or quotes are wrapped in double quotes
/// - Backslashes before quotes are doubled
/// - Quotes inside the argument are escaped as \"
/// - Trailing backslashes are doubled (since they precede the closing quote)
///
/// # References
/// - <https://docs.microsoft.com/en-us/cpp/c-language/parsing-c-command-line-arguments>
/// - <https://daviddeley.com/autohotkey/parameters/parameters.htm>
fn escape_argument(arg: &OsStr) -> Vec<u16> {
    let arg_str = arg.to_string_lossy();

    // Check if argument needs quoting
    let needs_quoting = arg_str.is_empty()
        || arg_str.contains(' ')
        || arg_str.contains('\t')
        || arg_str.contains('"')
        || arg_str.contains('\\');

    if !needs_quoting {
        return to_wide_string(arg);
    }

    let mut result = Vec::new();
    result.push(u16::from(b'"')); // Opening quote

    let chars: Vec<char> = arg_str.chars().collect();
    let mut i = 0;

    while i < chars.len() {
        let c = chars[i];

        if c == '\\' {
            // Count consecutive backslashes
            let mut num_backslashes = 0;
            while i < chars.len() && chars[i] == '\\' {
                num_backslashes += 1;
                i += 1;
            }

            if i < chars.len() && chars[i] == '"' {
                // Backslashes before a quote: double them and escape the quote
                for _ in 0..(num_backslashes * 2) {
                    result.push(u16::from(b'\\'));
                }
                result.push(u16::from(b'\\'));
                result.push(u16::from(b'"'));
                i += 1;
            } else if i >= chars.len() {
                // Trailing backslashes: double them (they'll precede closing quote)
                for _ in 0..(num_backslashes * 2) {
                    result.push(u16::from(b'\\'));
                }
            } else {
                // Backslashes not before a quote: keep them as-is
                for _ in 0..num_backslashes {
                    result.push(u16::from(b'\\'));
                }
            }
        } else if c == '"' {
            // Quote without preceding backslash: escape it
            result.push(u16::from(b'\\'));
            result.push(u16::from(b'"'));
            i += 1;
        } else {
            // Regular character
            for code_unit in c.encode_utf16(&mut [0u16; 2]) {
                result.push(*code_unit);
            }
            i += 1;
        }
    }

    result.push(u16::from(b'"')); // Closing quote
    result
}

/// Build a Windows environment block from a `HashMap`.
fn build_environment_block(
    env: &std::collections::HashMap<std::ffi::OsString, std::ffi::OsString>,
) -> Vec<u16> {
    let mut block = Vec::new();

    for (key, value) in env {
        block.extend(to_wide_string(key));
        block.push(u16::from(b'='));
        block.extend(to_wide_string(value));
        block.push(0);
    }

    block.push(0); // Double null terminator
    block
}

/// Create a job object for process management.
fn create_job_object() -> Result<OwnedHandle> {
    // SAFETY: null parameters create an unnamed job
    let job = unsafe { CreateJobObjectW(ptr::null(), ptr::null()) };

    if job.is_null() {
        return Err(PtyError::Spawn(io::Error::last_os_error()));
    }
    // SAFETY: the new unnamed job handle is non-null and owned by this caller.
    let job = unsafe { OwnedHandle::from_raw_handle(job) };

    // Configure job to kill child processes when job handle is closed.
    // SAFETY: JOBOBJECT_EXTENDED_LIMIT_INFORMATION is plain-old-data; zero-init is
    // the documented starting state before setting LimitFlags below.
    let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = unsafe { std::mem::zeroed() };
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;

    // SAFETY: job handle and info are valid
    let result = unsafe {
        SetInformationJobObject(
            job.as_raw_handle(),
            JobObjectExtendedLimitInformation,
            (&raw const info).cast(),
            std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        )
    };

    if result == FALSE {
        return Err(PtyError::Spawn(io::Error::last_os_error()));
    }
    Ok(job)
}

/// Retain pointer-aligned storage and release initialized Win32 attributes first.
struct AttributeList(Vec<usize>);

impl Drop for AttributeList {
    fn drop(&mut self) {
        // SAFETY: we construct this wrapper only after initialization succeeds.
        unsafe { DeleteProcThreadAttributeList(self.0.as_mut_ptr().cast()) };
    }
}

/// Create extended startup info with pseudo console attribute.
fn create_startup_info(hpc: HPCON) -> Result<(STARTUPINFOEXW, AttributeList)> {
    // Get required attribute list size
    let mut size: usize = 0;
    // SAFETY: Getting size with null buffer
    unsafe {
        InitializeProcThreadAttributeList(ptr::null_mut(), 1, 0, &raw mut size);
    }

    // Allocate attribute list
    if size == 0 {
        return Err(PtyError::Spawn(io::Error::last_os_error()));
    }
    let mut storage = vec![0usize; size.div_ceil(std::mem::size_of::<usize>())];

    // Initialize attribute list
    // SAFETY: buffer is properly sized
    let result = unsafe {
        InitializeProcThreadAttributeList(storage.as_mut_ptr().cast(), 1, 0, &raw mut size)
    };

    if result == FALSE {
        return Err(PtyError::Spawn(io::Error::last_os_error()));
    }

    let mut attr_list = AttributeList(storage);

    // Set pseudo console attribute
    // SAFETY: attribute list is initialized
    let result = unsafe {
        UpdateProcThreadAttribute(
            attr_list.0.as_mut_ptr().cast(),
            0,
            PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE as usize,
            hpc as *mut _,
            std::mem::size_of::<HPCON>(),
            ptr::null_mut(),
            ptr::null_mut(),
        )
    };

    if result == FALSE {
        return Err(PtyError::Spawn(io::Error::last_os_error()));
    }

    // SAFETY: STARTUPINFOEXW is plain-old-data; zero-init is the documented
    // baseline. cb and lpAttributeList are set on the next two lines.
    let mut startup_info: STARTUPINFOEXW = unsafe { std::mem::zeroed() };
    startup_info.StartupInfo.cb = std::mem::size_of::<STARTUPINFOEXW>() as u32;
    startup_info.lpAttributeList = attr_list.0.as_mut_ptr().cast();

    // Opt out of receiving this process's standard handles.
    //
    // Without STARTF_USESTDHANDLES, Windows *duplicates* the parent's standard
    // handles into a console-subsystem child — a legacy convenience path that
    // `bInheritHandles = FALSE` does not disable. ConPTY's startup only undoes
    // that for copied *console* handles, so a parent whose own stdio is
    // redirected to a pipe or file (a service, a daemon, a CI runner,
    // `host.exe > log.txt`) leaks those handles to the child: its output
    // bypasses the pseudoconsole entirely and its input comes from the parent's
    // stream rather than the PTY.
    //
    // Setting the flag with all three handle fields left NULL is how Windows
    // Terminal spawns ConPTY children. `bInheritHandles` stays FALSE because no
    // real handles are supplied; the pseudoconsole attribute set above is what
    // gives the child its console.
    //
    // See https://github.com/microsoft/terminal/issues/11276 and the
    // `std_handles_are_conpty_not_parents` regression test.
    startup_info.StartupInfo.dwFlags |= STARTF_USESTDHANDLES;
    // hStdInput/hStdOutput/hStdError intentionally remain NULL from zeroed().

    Ok((startup_info, attr_list))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wide_string_conversion() {
        let s = OsStr::new("hello");
        let wide = to_wide_string(s);
        assert_eq!(
            wide,
            vec![
                u16::from(b'h'),
                u16::from(b'e'),
                u16::from(b'l'),
                u16::from(b'l'),
                u16::from(b'o')
            ]
        );
    }

    /// Helper to convert escaped Vec<u16> back to String for testing.
    fn wide_to_string(wide: &[u16]) -> String {
        String::from_utf16_lossy(wide)
    }

    #[test]
    fn escape_simple_argument() {
        // Simple argument without special characters - no quoting needed
        let arg = OsStr::new("hello");
        let escaped = escape_argument(arg);
        assert_eq!(wide_to_string(&escaped), "hello");
    }

    #[test]
    fn escape_argument_with_space() {
        // Argument with space needs quoting
        let arg = OsStr::new("hello world");
        let escaped = escape_argument(arg);
        assert_eq!(wide_to_string(&escaped), "\"hello world\"");
    }

    #[test]
    fn escape_argument_with_tab() {
        // Argument with tab needs quoting
        let arg = OsStr::new("hello\tworld");
        let escaped = escape_argument(arg);
        assert_eq!(wide_to_string(&escaped), "\"hello\tworld\"");
    }

    #[test]
    fn escape_empty_argument() {
        // Empty argument needs quoting
        let arg = OsStr::new("");
        let escaped = escape_argument(arg);
        assert_eq!(wide_to_string(&escaped), "\"\"");
    }

    #[test]
    fn escape_argument_with_quote() {
        // Embedded quote needs escaping
        let arg = OsStr::new("say \"hello\"");
        let escaped = escape_argument(arg);
        assert_eq!(wide_to_string(&escaped), "\"say \\\"hello\\\"\"");
    }

    #[test]
    fn escape_argument_with_backslash() {
        // Backslash not before quote - kept as-is inside quotes
        let arg = OsStr::new("C:\\Users\\test");
        let escaped = escape_argument(arg);
        assert_eq!(wide_to_string(&escaped), "\"C:\\Users\\test\"");
    }

    #[test]
    fn escape_argument_with_trailing_backslash() {
        // Trailing backslashes need to be doubled (they precede closing quote)
        let arg = OsStr::new("C:\\Users\\");
        let escaped = escape_argument(arg);
        assert_eq!(wide_to_string(&escaped), "\"C:\\Users\\\\\"");
    }

    #[test]
    fn escape_argument_with_multiple_trailing_backslashes() {
        // Multiple trailing backslashes all need doubling
        let arg = OsStr::new("path\\\\");
        let escaped = escape_argument(arg);
        assert_eq!(wide_to_string(&escaped), "\"path\\\\\\\\\"");
    }

    #[test]
    fn escape_argument_backslash_before_quote() {
        // Backslash before quote: double the backslash and escape the quote
        let arg = OsStr::new("test\\\"value");
        let escaped = escape_argument(arg);
        // \\ before " -> \\\\ + \"
        assert_eq!(wide_to_string(&escaped), "\"test\\\\\\\"value\"");
    }

    #[test]
    fn escape_argument_multiple_backslashes_before_quote() {
        // Multiple backslashes before quote
        let arg = OsStr::new("test\\\\\"value");
        let escaped = escape_argument(arg);
        // \\\\ before " -> \\\\\\\\ + \"
        assert_eq!(wide_to_string(&escaped), "\"test\\\\\\\\\\\"value\"");
    }

    #[test]
    fn escape_complex_path() {
        // Complex Windows path with spaces
        let arg = OsStr::new("C:\\Program Files\\My App\\bin");
        let escaped = escape_argument(arg);
        assert_eq!(
            wide_to_string(&escaped),
            "\"C:\\Program Files\\My App\\bin\""
        );
    }

    #[test]
    fn escape_unc_path() {
        // UNC path
        let arg = OsStr::new("\\\\server\\share\\folder");
        let escaped = escape_argument(arg);
        assert_eq!(wide_to_string(&escaped), "\"\\\\server\\share\\folder\"");
    }
}
