"""Trusted stdlib-only bootstrap for a bounded builder subprocess."""

import ctypes
import errno
import os
import platform
import resource
import sys

_BPF_LD_W_ABS = 0x20
_BPF_JMP_JEQ_K = 0x15
_BPF_JMP_JSET_K = 0x45
_BPF_RET_K = 0x06
_SECCOMP_RET_KILL_PROCESS = 0x80000000
_SECCOMP_RET_ERRNO = 0x00050000
_SECCOMP_RET_ALLOW = 0x7FFF0000
_SECCOMP_X32_SYSCALL_BIT = 0x40000000
_PR_SET_SECCOMP = 22
_PR_SET_NO_NEW_PRIVS = 38
_SECCOMP_MODE_FILTER = 2

_SECCOMP_ARCHES: dict[str, tuple[int, tuple[int, ...], bool]] = {
    # Linux UAPI audit architectures and syscall numbers. Reject x32 and any
    # other compatibility ABI rather than risk applying the wrong syscall map.
    # Also deny cross-process FD syscalls. The shared filesystem and network
    # namespace still require a separate containment boundary.
    "x86_64": (
        0xC000003E,
        (41, 53, 42, 44, 46, 307, 425, 426, 427, 101, 310, 311, 434, 438),
        True,
    ),
    "aarch64": (
        0xC00000B7,
        (198, 199, 203, 206, 211, 269, 425, 426, 427, 117, 270, 271, 434, 438),
        False,
    ),
}


class _SockFilter(ctypes.Structure):
    _fields_ = [
        ("code", ctypes.c_ushort),
        ("jt", ctypes.c_ubyte),
        ("jf", ctypes.c_ubyte),
        ("k", ctypes.c_uint32),
    ]


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(_SockFilter))]


def _set_limit(kind: int, ceiling: int) -> None:
    """Apply a ceiling without raising the inherited hard limit."""
    _, hard = resource.getrlimit(kind)
    limit = ceiling if hard == resource.RLIM_INFINITY else min(ceiling, hard)
    resource.setrlimit(kind, (limit, limit))


def _apply_limits(cpu_seconds: int, file_bytes: int) -> None:
    """Apply the resource ceilings before replacing this process with Bun."""
    for kind, ceiling in (
        (resource.RLIMIT_CPU, cpu_seconds),
        (resource.RLIMIT_FSIZE, file_bytes),
        (resource.RLIMIT_NOFILE, 256),
        (resource.RLIMIT_AS, 1024 * 1024 * 1024),
    ):
        _set_limit(kind, ceiling)


def _install_network_seccomp() -> None:
    """Deny selected networking and process-FD syscalls before tool exec."""
    if sys.platform != "linux":
        raise OSError(errno.ENOTSUP, "Linux seccomp is required")
    architecture = _SECCOMP_ARCHES.get(platform.machine().lower())
    if architecture is None:
        raise OSError(errno.ENOTSUP, "unsupported seccomp architecture")
    audit_arch, denied_syscalls, reject_x32 = architecture

    instructions = [
        (_BPF_LD_W_ABS, 0, 0, 4),  # seccomp_data.arch
        (_BPF_JMP_JEQ_K, 1, 0, audit_arch),
        (_BPF_RET_K, 0, 0, _SECCOMP_RET_KILL_PROCESS),
        (_BPF_LD_W_ABS, 0, 0, 0),  # seccomp_data.nr
    ]
    if reject_x32:
        instructions.extend(
            [
                (_BPF_JMP_JSET_K, 0, 1, _SECCOMP_X32_SYSCALL_BIT),
                (_BPF_RET_K, 0, 0, _SECCOMP_RET_ERRNO | errno.EPERM),
            ]
        )
    for syscall_number in denied_syscalls:
        instructions.extend(
            [
                (_BPF_JMP_JEQ_K, 0, 1, syscall_number),
                (_BPF_RET_K, 0, 0, _SECCOMP_RET_ERRNO | errno.EPERM),
            ]
        )
    instructions.append((_BPF_RET_K, 0, 0, _SECCOMP_RET_ALLOW))
    filters = (_SockFilter * len(instructions))(*(_SockFilter(*item) for item in instructions))
    program = _SockFprog(len(filters), ctypes.cast(filters, ctypes.POINTER(_SockFilter)))

    libc = ctypes.CDLL(None, use_errno=True)
    prctl = libc.prctl
    prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    prctl.restype = ctypes.c_int
    for option, arg2, arg3 in (
        (_PR_SET_NO_NEW_PRIVS, 1, 0),
        (_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.addressof(program)),
    ):
        ctypes.set_errno(0)
        if prctl(option, arg2, arg3, 0, 0) != 0:
            error_number = ctypes.get_errno()
            raise OSError(error_number, os.strerror(error_number))


def _apply_builder_limits_and_filter(cpu_seconds: int, file_bytes: int) -> None:
    """Install resource and syscall controls before the requested tool execs."""
    _apply_limits(cpu_seconds, file_bytes)
    _install_network_seccomp()


def _write_error(message: str) -> None:
    os.write(2, f"{message}\n".encode())


def main(arguments: list[str] | None = None) -> int:
    """Parse the trusted launcher arguments, apply policy, then exec the tool."""
    args = sys.argv[1:] if arguments is None else arguments
    separator = args.index("--") if "--" in args else -1
    fallback_marker = args[3] if len(args) > 3 else "artifact-builder: launcher setup failed"
    if separator != 4 or separator + 1 >= len(args):
        _write_error(fallback_marker)
        return 125
    try:
        cpu_seconds, max_output, setup_exit_code = map(int, args[:3])
        failure_marker = args[3]
    except ValueError:
        _write_error(fallback_marker)
        return 125
    if setup_exit_code < 1:
        _write_error(failure_marker)
        return 125
    if cpu_seconds < 1 or max_output < 1:
        _write_error(failure_marker)
        return setup_exit_code

    try:
        _apply_builder_limits_and_filter(cpu_seconds, max_output)
    except Exception:
        _write_error(failure_marker)
        return setup_exit_code

    command = args[separator + 1 :]
    try:
        # The validated tool argv replaces this launcher; no shell interprets it.
        os.execvpe(command[0], command, os.environ)  # noqa: S606 -- fixed argv; never invoke a shell
    except OSError:
        _write_error("artifact-builder: could not start tool")
        return 127
    return 127


if __name__ == "__main__":
    raise SystemExit(main())
