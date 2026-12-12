"""Unit tests for the stdlib-only artifact-builder bootstrap."""

import ctypes
import errno
import importlib.util
import runpy
import sys
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("resource")

BACKEND_ROOT = Path(__file__).resolve().parent.parent
LAUNCHER_PATH = BACKEND_ROOT / "app" / "services" / "_artifact_builder_launcher.py"
SPEC = importlib.util.spec_from_file_location("artifact_builder_launcher_under_test", LAUNCHER_PATH)
assert SPEC is not None and SPEC.loader is not None
launcher = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = launcher
SPEC.loader.exec_module(launcher)

pytestmark = pytest.mark.security


class _FakePrctl:
    def __init__(self, fail_call: int | None = None) -> None:
        self.fail_call = fail_call
        self.calls: list[tuple[int, int, int, int, int]] = []
        self.instructions: tuple[tuple[int, int, int, int], ...] = ()
        self.argtypes: list[object] | None = None
        self.restype: object = None

    def __call__(self, option: int, arg2: int, arg3: int, arg4: int, arg5: int) -> int:
        self.calls.append((option, arg2, arg3, arg4, arg5))
        if self.fail_call == len(self.calls):
            ctypes.set_errno(errno.EPERM)
            return -1
        if option == launcher._PR_SET_SECCOMP:
            program = launcher._SockFprog.from_address(arg3)
            filter_array = launcher._SockFilter * program.len
            filters = ctypes.cast(program.filter, ctypes.POINTER(filter_array)).contents
            self.instructions = tuple(
                (item.code, item.jt, item.jf, item.k) for item in filters
            )
        return 0


def _fake_libc(monkeypatch: pytest.MonkeyPatch, fail_call: int | None = None) -> _FakePrctl:
    prctl = _FakePrctl(fail_call)

    def load_libc(name: str | None, *, use_errno: bool) -> SimpleNamespace:
        assert name is None
        assert use_errno is True
        return SimpleNamespace(prctl=prctl)

    monkeypatch.setattr(launcher.ctypes, "CDLL", load_libc)
    return prctl


def _valid_arguments() -> list[str]:
    return ["5", "2048", "125", "builder restrictions unavailable", "--", "/bin/tool", "arg"]


@pytest.mark.parametrize(
    ("hard_limit", "ceiling", "expected"),
    [(launcher.resource.RLIM_INFINITY, 10, 10), (9, 12, 9)],
)
def test_set_limit_never_raises_the_inherited_hard_limit(
    monkeypatch: pytest.MonkeyPatch,
    hard_limit: int,
    ceiling: int,
    expected: int,
) -> None:
    calls: list[tuple[int, tuple[int, int]]] = []
    fake_resource = SimpleNamespace(
        RLIM_INFINITY=launcher.resource.RLIM_INFINITY,
        getrlimit=lambda _kind: (4, hard_limit),
        setrlimit=lambda kind, limits: calls.append((kind, limits)),
    )
    monkeypatch.setattr(launcher, "resource", fake_resource)

    launcher._set_limit(17, ceiling)

    assert calls == [(17, (expected, expected))]


def test_apply_limits_sets_cpu_file_descriptor_memory_and_output_ceilings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(launcher, "_set_limit", lambda kind, ceiling: calls.append((kind, ceiling)))

    launcher._apply_limits(7, 4096)

    assert calls == [
        (launcher.resource.RLIMIT_CPU, 7),
        (launcher.resource.RLIMIT_FSIZE, 4096),
        (launcher.resource.RLIMIT_NOFILE, 256),
        (launcher.resource.RLIMIT_AS, 1024 * 1024 * 1024),
    ]


@pytest.mark.parametrize(
    ("system", "machine"),
    [("win32", "x86_64"), ("linux", "riscv64")],
)
def test_filter_requires_linux_and_a_supported_architecture(
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    machine: str,
) -> None:
    monkeypatch.setattr(launcher.sys, "platform", system)
    monkeypatch.setattr(launcher.platform, "machine", lambda: machine)

    with pytest.raises(OSError) as caught:
        launcher._install_network_seccomp()

    assert caught.value.errno == errno.ENOTSUP


@pytest.mark.parametrize(
    ("machine", "audit_arch", "denied_syscalls", "reject_x32"),
    [
        (
            "x86_64",
            0xC000003E,
            (41, 53, 42, 44, 46, 307, 425, 426, 427, 101, 310, 311, 434, 438),
            True,
        ),
        (
            "aarch64",
            0xC00000B7,
            (198, 199, 203, 206, 211, 269, 425, 426, 427, 117, 270, 271, 434, 438),
            False,
        ),
    ],
)
def test_filter_builds_architecture_specific_seccomp_policy(
    monkeypatch: pytest.MonkeyPatch,
    machine: str,
    audit_arch: int,
    denied_syscalls: tuple[int, ...],
    reject_x32: bool,
) -> None:
    monkeypatch.setattr(launcher.sys, "platform", "linux")
    monkeypatch.setattr(launcher.platform, "machine", lambda: machine)
    prctl = _fake_libc(monkeypatch)

    launcher._install_network_seccomp()

    assert [call[0] for call in prctl.calls] == [
        launcher._PR_SET_NO_NEW_PRIVS,
        launcher._PR_SET_SECCOMP,
    ]
    assert prctl.calls[0][1:] == (1, 0, 0, 0)
    assert prctl.calls[1][1] == launcher._SECCOMP_MODE_FILTER
    assert prctl.calls[1][2] != 0
    instructions = prctl.instructions
    assert instructions[:4] == (
        (launcher._BPF_LD_W_ABS, 0, 0, 4),
        (launcher._BPF_JMP_JEQ_K, 1, 0, audit_arch),
        (launcher._BPF_RET_K, 0, 0, launcher._SECCOMP_RET_KILL_PROCESS),
        (launcher._BPF_LD_W_ABS, 0, 0, 0),
    )
    cursor = 4
    if reject_x32:
        assert instructions[cursor : cursor + 2] == (
            (launcher._BPF_JMP_JSET_K, 0, 1, launcher._SECCOMP_X32_SYSCALL_BIT),
            (launcher._BPF_RET_K, 0, 0, launcher._SECCOMP_RET_ERRNO | errno.EPERM),
        )
        cursor += 2
    for syscall_number in denied_syscalls:
        assert instructions[cursor : cursor + 2] == (
            (launcher._BPF_JMP_JEQ_K, 0, 1, syscall_number),
            (launcher._BPF_RET_K, 0, 0, launcher._SECCOMP_RET_ERRNO | errno.EPERM),
        )
        cursor += 2
    assert instructions[cursor:] == (
        (launcher._BPF_RET_K, 0, 0, launcher._SECCOMP_RET_ALLOW),
    )


@pytest.mark.parametrize("fail_call", [1, 2])
def test_filter_refuses_when_either_prctl_operation_fails(
    monkeypatch: pytest.MonkeyPatch,
    fail_call: int,
) -> None:
    monkeypatch.setattr(launcher.sys, "platform", "linux")
    monkeypatch.setattr(launcher.platform, "machine", lambda: "x86_64")
    prctl = _fake_libc(monkeypatch, fail_call=fail_call)

    with pytest.raises(OSError) as caught:
        launcher._install_network_seccomp()

    assert caught.value.errno == errno.EPERM
    assert len(prctl.calls) == fail_call


def test_builder_policy_applies_limits_before_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, int, int]] = []
    monkeypatch.setattr(
        launcher,
        "_apply_limits",
        lambda cpu, output: calls.append(("limits", cpu, output)),
    )
    monkeypatch.setattr(
        launcher,
        "_install_network_seccomp",
        lambda: calls.append(("filter", 0, 0)),
    )

    launcher._apply_builder_limits_and_filter(5, 2048)

    assert calls == [("limits", 5, 2048), ("filter", 0, 0)]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["1", "2", "125", "explicit marker"], "explicit marker"),
        (["1", "2", "125", "explicit marker", "--"], "explicit marker"),
    ],
)
def test_main_refuses_malformed_argument_shapes(
    capfd: pytest.CaptureFixture[str],
    arguments: list[str],
    message: str,
) -> None:
    assert launcher.main(arguments) == 125
    assert capfd.readouterr().err.strip() == message


def test_executable_entry_point_refuses_missing_arguments(
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "argv", [str(LAUNCHER_PATH), "--"])

    with pytest.raises(SystemExit) as caught:
        runpy.run_path(str(LAUNCHER_PATH), run_name="__main__")

    assert caught.value.code == 125
    assert capfd.readouterr().err.strip() == "artifact-builder: launcher setup failed"


def test_main_refuses_noninteger_restriction_arguments(capfd: pytest.CaptureFixture[str]) -> None:
    arguments = ["not-a-number", "2", "125", "explicit marker", "--", "/bin/tool"]

    assert launcher.main(arguments) == 125
    assert capfd.readouterr().err.strip() == "explicit marker"


@pytest.mark.parametrize(
    ("arguments", "expected_code"),
    [
        (["0", "2", "17", "explicit marker", "--", "/bin/tool"], 17),
        (["1", "0", "17", "explicit marker", "--", "/bin/tool"], 17),
        (["1", "2", "0", "explicit marker", "--", "/bin/tool"], 125),
    ],
)
def test_main_refuses_nonpositive_restriction_values(
    capfd: pytest.CaptureFixture[str],
    arguments: list[str],
    expected_code: int,
) -> None:
    assert launcher.main(arguments) == expected_code
    assert capfd.readouterr().err.strip() == "explicit marker"


def test_main_does_not_exec_when_restriction_setup_fails(
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    def fail_setup(_cpu: int, _output: int) -> None:
        raise OSError(errno.EPERM, "restriction setup refused")

    exec_calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(launcher, "_apply_builder_limits_and_filter", fail_setup)
    monkeypatch.setattr(launcher.os, "execvpe", lambda *args: exec_calls.append(args))

    assert launcher.main(_valid_arguments()) == 125
    assert exec_calls == []
    assert capfd.readouterr().err.strip() == "builder restrictions unavailable"


def test_main_execs_the_fixed_argv_without_a_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    exec_calls: list[tuple[str, list[str], Mapping[str, str]]] = []

    def record_exec(file: str, argv: list[str], env: Mapping[str, str]) -> None:
        exec_calls.append((file, argv, env))

    monkeypatch.setattr(launcher, "_apply_builder_limits_and_filter", lambda _cpu, _output: None)
    monkeypatch.setattr(launcher.os, "execvpe", record_exec)

    assert launcher.main(_valid_arguments()) == 127
    assert exec_calls[0][:2] == ("/bin/tool", ["/bin/tool", "arg"])


def test_main_reports_exec_failure(monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    def fail_exec(_file: str, _argv: list[str], _env: Mapping[str, str]) -> None:
        raise OSError(errno.ENOENT, "tool unavailable")

    monkeypatch.setattr(launcher, "_apply_builder_limits_and_filter", lambda _cpu, _output: None)
    monkeypatch.setattr(launcher.os, "execvpe", fail_exec)

    assert launcher.main(_valid_arguments()) == 127
    assert capfd.readouterr().err.strip() == "artifact-builder: could not start tool"
