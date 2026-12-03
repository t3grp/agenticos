/data/.profile: line 29: /tmp/agenticos-ci-tools/bin/env: No such file or directory
# rust-pty 0.6.1

Source archive: https://static.crates.io/crates/rust-pty/rust-pty-0.6.1.crate
SHA-256: `4de1b120d5d4626d68793e8790c89aeb3bb24cdc05309ea24ec89db4fcc790e1`
Upstream source: https://github.com/praxiomlabs/rust-expect/tree/d5e96c4bb8bd3914b0faf3ee984dd4308b1b5cac/crates/rust-pty

The package declares MIT OR Apache-2.0. LICENSE-MIT and LICENSE-APACHE come from the upstream repository root at the commit above.

The local Windows-first patch in `src/windows.rs`, `src/windows/child.rs`, and `src/traits.rs` requires a kill-on-close Job Object, assigns each suspended ConPTY child before resuming it, and exposes termination through the same owned job handle. `src/windows/async_adapter.rs` queues bounded writes to blocking workers so Win32 pipe writes do not block Tokio polls; `src/windows/conpty.rs` serializes resize against handle close. The application also keeps the returned child/job owner through sign-in and runtime cancellation and leader-exit cleanup. Unix use is disabled by the application until equivalent descendant containment exists. Preserve these changes and this provenance record when updating the package.
