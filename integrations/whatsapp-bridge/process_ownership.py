"""Fail-closed Linux process ownership for the personal bridge.

Deployment must independently establish that all bridge containers see this
same local inode. Checking a path inside one container cannot establish that.
"""

import ctypes
import errno
import fcntl
import os
import stat
import sys
from pathlib import Path

_LOCAL_FILESYSTEMS = {0xEF53, 0x58465342, 0x9123683E}  # ext, XFS, Btrfs
_PUBLIC_FAILURE_CODES = frozenset({
    "unsafe_lock_topology", "unsafe_lock_inode", "lock_filesystem_unavailable",
    "unsupported_lock_filesystem", "ownership_busy", "lock_unavailable",
    "missing_command", "unsafe_journal_topology", "unsafe_journal_inode",
    "invalid_ownership_command",
})


class OwnershipError(RuntimeError):
    pass


def _protected_directory(path: str) -> None:
    """Require root-owned, non-writable, non-symlink ancestors."""
    if not Path(path).is_absolute() or os.geteuid() == 0:
        raise OwnershipError("unsafe_lock_topology")
    current = "/"
    for part in [""] + [p for p in path.split("/") if p]:
        if part in {".", ".."}:
            raise OwnershipError("unsafe_lock_topology")
        if part:
            current = str(Path(current) / part)
        info = os.lstat(current)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise OwnershipError("unsafe_lock_topology")


def _verify_topology(fd: int, parent: str, name: str) -> None:
    _protected_directory(parent)
    opened = os.fstat(fd)
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        named = os.stat(name, dir_fd=directory, follow_symlinks=False)
    finally:
        os.close(directory)
    if (
        not stat.S_ISREG(opened.st_mode)
        or opened.st_uid != 0
        or opened.st_nlink != 1
        or opened.st_mode & 0o022
        or (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino)
    ):
        raise OwnershipError("unsafe_lock_inode")
    # fstatfs begins with a native long f_type on Linux; the buffer is larger
    # than every supported Linux statfs structure.
    buffer = ctypes.create_string_buffer(256)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.fstatfs(fd, buffer) != 0:
        raise OwnershipError("lock_filesystem_unavailable")
    if (
        ctypes.cast(buffer, ctypes.POINTER(ctypes.c_long)).contents.value
        not in _LOCAL_FILESYSTEMS
    ):
        raise OwnershipError("unsupported_lock_filesystem")


def acquire(path: str) -> int:
    """Acquire without expiry or stealing; caller must retain the returned fd."""
    if sys.platform != "linux" or not Path(path).is_absolute():
        raise OwnershipError("unsafe_lock_topology")
    parent, name = os.path.split(path)
    if not name or name in {".", ".."}:
        raise OwnershipError("unsafe_lock_topology")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        try:
            _verify_topology(fd, parent, name)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.set_inheritable(fd, True)
        except BaseException:
            os.close(fd)
            raise
        else:
            return fd
    except OSError as exc:
        code = (
            "ownership_busy"
            if exc.errno in {errno.EAGAIN, errno.EACCES}
            else "lock_unavailable"
        )
        raise OwnershipError(code) from None


def exec_owned(path: str, command: list[str]) -> None:
    """Replace this process while retaining ownership until it exits."""
    if not command:
        raise OwnershipError("missing_command")
    fd = acquire(path)
    os.environ["WHATSAPP_BRIDGE_OWNERSHIP_FD"] = str(fd)
    try:
        # This supervisor intentionally executes the command supplied by its caller.
        os.execvp(command[0], command)  # noqa: S606
    finally:
        os.close(fd)


def verify_existing(path: str, fd: int) -> None:
    """Verify topology and acquire the inherited open-file lock, or fail closed."""
    if sys.platform != "linux" or not Path(path).is_absolute() or fd < 3:
        raise OwnershipError("unsafe_lock_topology")
    parent, name = os.path.split(path)
    try:
        _verify_topology(fd, parent, name)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        code = (
            "ownership_busy"
            if exc.errno in {errno.EAGAIN, errno.EACCES}
            else "lock_unavailable"
        )
        raise OwnershipError(code) from None


def verify_journal(path: str, fd: int, lock_fd: int) -> None:
    """Verify the inherited append-only journal is the named protected local inode."""
    if sys.platform != "linux" or not Path(path).is_absolute() or min(fd, lock_fd) < 3:
        raise OwnershipError("unsafe_journal_topology")
    parent, name = os.path.split(path)
    _protected_directory(parent)
    opened = os.fstat(fd)
    named = Path(path).stat(follow_symlinks=False)
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    if (
        not name
        or not stat.S_ISREG(opened.st_mode)
        or opened.st_uid != 0
        or opened.st_nlink != 1
        or opened.st_mode & 0o002
        or (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino)
        or opened.st_dev != os.fstat(lock_fd).st_dev
        or flags & os.O_ACCMODE != os.O_RDWR
        or not flags & os.O_APPEND
    ):
        raise OwnershipError("unsafe_journal_inode")


if __name__ == "__main__":
    try:
        path = os.environ.get("WHATSAPP_BRIDGE_LOCK_PATH", "")
        if len(sys.argv) == 3 and sys.argv[1] == "verify":
            verify_existing(path, int(sys.argv[2]))
        elif len(sys.argv) == 4 and sys.argv[1] == "verify-journal":
            verify_journal(
                os.environ.get("WHATSAPP_BRIDGE_JOURNAL_PATH", ""),
                int(sys.argv[2]),
                int(sys.argv[3]),
            )
        elif len(sys.argv) >= 3 and sys.argv[1] == "exec":
            exec_owned(path, sys.argv[2:])
        else:
            # Use the same fail-closed handler as all other ownership errors.
            raise OwnershipError("invalid_ownership_command")  # noqa: TRY301
    except OwnershipError as exc:
        code = exc.args[0] if len(exc.args) == 1 else None
        if isinstance(code, str) and code in _PUBLIC_FAILURE_CODES:
            sys.stderr.write(f"Bridge ownership unavailable: {code}\n")
        else:
            sys.stderr.write("Bridge ownership unavailable\n")
        sys.exit(1)
    except ValueError:
        sys.stderr.write("Bridge ownership unavailable\n")
        sys.exit(1)
