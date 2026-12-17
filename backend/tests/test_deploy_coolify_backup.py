"""Backup chunk/retry guards in scripts/deploy_coolify.py (Deploy #23).

Chunk uploads write idempotent per-chunk part files, not appends to a
shared file: a late `rm -f` refire wiped earlier chunks mid-upload
and failed the staging deploy of v1.125.0-t3.4 (run 49941933629).
"""

import hashlib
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


def test_part_size_accepts_exact():
    deploy.verify_part_size("180\n", 180, "SAS", 1)


def test_part_size_rejects_wrong_size():
    with pytest.raises(deploy._UploadMismatch, match="chunk 7 size mismatch"):
        deploy.verify_part_size("180\n", 1260, "pg_dump setup", 7)


def test_chunk_write_truncates_own_part_file():
    command = deploy.chunk_write_command("abc", "0123abcd", 2)
    assert command == "printf %s 'abc' > /tmp/u0123abcd.p0002; wc -c </tmp/u0123abcd.p0002"
    assert ">>" not in command


@pytest.mark.security
def test_chunk_write_secret_uses_umask_and_escapes_quotes():
    command = deploy.chunk_write_command("a'b", "0123abcd", 0, secret=True)
    assert command.startswith("umask 077; printf %s 'a'\\''b' > /tmp/u0123abcd.p0000")


def test_chunk_commands_fit_task_limit_even_with_quotes():
    for payload in ("x" * 500, "'" * 500, "a'b" * 200):
        for index, chunk in enumerate(deploy.split_chunks(payload)):
            command = deploy.chunk_write_command(chunk, "0123abcd", index, secret=True)
            assert len(command) <= 255
    assert "".join(deploy.split_chunks("a'b" * 200)) == "a'b" * 200


def test_assemble_command_orders_parts_and_drops_them():
    command = deploy.assemble_command("0123abcd", "/tmp/pgsetup.b64")
    assert command == (
        "cat /tmp/u0123abcd.p* > /tmp/pgsetup.b64 && sha256sum /tmp/pgsetup.b64 "
        "&& rm -f /tmp/u0123abcd.p*"
    )
    assert len(command) <= 255


@pytest.mark.security
def test_assemble_command_secret_recreates_target_under_umask():
    command = deploy.assemble_command("0123abcd", "/tmp/u", secret=True)
    assert command.startswith("umask 077; rm -f /tmp/u; cat /tmp/u0123abcd.p* > /tmp/u")
    assert len(command) <= 255


class FakeCoolify:
    """Records run_task calls and replays programmed outputs."""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []

    def run_task(self, name, container, command, timeout=900):
        self.calls.append((name, command))
        return self.outputs.pop(0)


def _upload(fake, payload, secret=False):
    with mock.patch.object(deploy.secrets, "token_hex", side_effect=["aaaa0001", "bbbb0002"]):
        deploy.upload_payload(
            fake,
            "deploy-staging-x",
            "url",
            "api",
            payload,
            "backup SAS URL",
            "/tmp/u",
            secret=secret,
        )


def test_upload_happy_path_has_no_pre_upload_rm():
    payload = "y" * 400
    sha = hashlib.sha256(payload.encode()).hexdigest()
    fake = FakeCoolify(["180\n", "180\n", "40\n", f"{sha}  /tmp/u\n"])
    _upload(fake, payload, secret=True)
    commands = [command for _name, command in fake.calls]
    assert len(commands) == 4
    assert all(">>" not in command for command in commands)
    assert commands[-1].startswith("umask 077; rm -f /tmp/u; cat /tmp/uaaaa0001.p*")


def test_upload_retries_once_with_fresh_token_on_size_mismatch():
    payload = "y" * 400
    sha = hashlib.sha256(payload.encode()).hexdigest()
    # Attempt 1: second chunk reports a wiped part; discard; attempt 2 ok.
    fake = FakeCoolify(["180\n", "0\n", "", "180\n", "180\n", "40\n", f"{sha}  /tmp/u\n"])
    _upload(fake, payload)
    commands = [command for _name, command in fake.calls]
    assert "rm -f /tmp/uaaaa0001.p* /tmp/u" in commands
    assert any("/tmp/ubbbb0002.p0000" in command for command in commands)


def test_upload_retries_once_on_hash_mismatch():
    payload = "y" * 10
    sha = hashlib.sha256(payload.encode()).hexdigest()
    fake = FakeCoolify(["10\n", "0" * 64 + "  /tmp/u\n", "", "10\n", f"{sha}  /tmp/u\n"])
    _upload(fake, payload)
    assert any("bbbb0002" in command for _name, command in fake.calls)


def test_upload_second_mismatch_fails_and_discards_parts(capsys):
    payload = "secret-sas-value"
    fake = FakeCoolify(["0\n", "", "0\n", ""])
    with pytest.raises(SystemExit, match="size mismatch"):
        _upload(fake, payload, secret=True)
    commands = [command for _name, command in fake.calls]
    assert commands[-1] == "rm -f /tmp/ubbbb0002.p* /tmp/u"
    assert payload not in capsys.readouterr().out


def test_upload_empty_payload_refused():
    with pytest.raises(SystemExit, match="empty"):
        _upload(FakeCoolify([]), "")


def test_backup_attempts_retry_after_corruption():
    outcomes = iter([False, False, True])
    assert deploy.run_backup_attempts(lambda _i: next(outcomes)) is True


def test_backup_attempts_exhausted_never_verified():
    assert deploy.run_backup_attempts(lambda _i: False) is False


def test_azure_blob_size_parses_content_length():
    done = subprocess.CompletedProcess([], 0, stdout="12345\n", stderr="")
    with mock.patch.object(deploy.subprocess, "run", return_value=done):
        assert deploy.azure_blob_size("acct", "cont", "blob") == 12345

