"""Native and image producers share a fresh build and a fail-closed audit."""

import importlib.util
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

SPEC = importlib.util.spec_from_file_location(
    "build_frontend_help", Path(__file__).resolve().parents[2] / "scripts/build_frontend_help.py"
)
assert SPEC is not None and SPEC.loader is not None
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


def test_fresh_build_and_complete_audit_share_the_selected_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Mock()
    monkeypatch.setattr(builder.subprocess, "run", run)
    builder.build(tmp_path / "help", tmp_path / "links.json")
    build, audit = run.call_args_list
    assert build.args[0] == [
        sys.executable,
        "-m",
        "mkdocs",
        "build",
        "--strict",
        "--clean",
        "--config-file",
        str(builder.ROOT / "mkdocs.yml"),
        "--site-dir",
        str(tmp_path / "help"),
    ]
    assert audit.args[0] == [
        sys.executable,
        str(builder.ROOT / "scripts/check_help_links.py"),
        str(tmp_path / "help"),
        "--flat-aliases",
        "--report",
        str(tmp_path / "links.json"),
    ]
    assert build.kwargs == audit.kwargs == {"cwd": builder.ROOT, "check": True}


def test_a_failed_build_does_not_run_the_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Mock(side_effect=subprocess.CalledProcessError(1, "mkdocs"))
    monkeypatch.setattr(builder.subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        builder.build(tmp_path / "help", tmp_path / "links.json")
    assert run.call_count == 1
