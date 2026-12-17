"""Backup chunk/retry guards in scripts/deploy_coolify.py (Deploy #23)."""

import importlib.util
import pathlib
import subprocess
from unittest import mock

import pytest

_spec = importlib.util.spec_from_file_location(
    "deploy_coolify",
    pathlib.Path(__file__).resolve().parents[2] / "scripts" / "deploy_coolify.py",
)
deploy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(deploy)


def test_append_size_accepts_cumulative():
    deploy.verify_append_size("360\n", 360, "SAS")


def test_append_size_rejects_duplicate_chunk():
    with pytest.raises(SystemExit, match="size mismatch"):
        deploy.verify_append_size("540\n", 360, "SAS")


def test_backup_attempts_retry_after_corruption():
    outcomes = iter([False, False, True])
    assert deploy.run_backup_attempts(lambda _i: next(outcomes)) is True


def test_backup_attempts_exhausted_never_verified():
    assert deploy.run_backup_attempts(lambda _i: False) is False


def test_azure_blob_size_parses_content_length():
    done = subprocess.CompletedProcess([], 0, stdout="12345\n", stderr="")
    with mock.patch.object(deploy.subprocess, "run", return_value=done):
        assert deploy.azure_blob_size("acct", "cont", "blob") == 12345


def test_append_size_ignores_surrounding_numbers():
    deploy.verify_append_size("task 42 finished\n180\n", 180, "SAS")


def test_chunk_uploads_overwrite_per_chunk_files():
    source = (
        pathlib.Path(__file__).resolve().parents[2] / "scripts" / "deploy_coolify.py"
    ).read_text()
    assert ">> /tmp/pgsetup.b64" not in source
    assert ">> /tmp/u;" not in source
    assert "pgsetup.b64.{part:03d}" in source
    assert "u.{number:03d}" in source
