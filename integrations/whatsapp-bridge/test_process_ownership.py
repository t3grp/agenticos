"""Synthetic Linux process tests against an actual protected local inode."""

import os
import signal
import subprocess
import sys
import unittest
from pathlib import Path

import process_ownership as ownership


class OwnershipTests(unittest.TestCase):
    def test_missing_and_relative_paths_fail_closed(self):
        for path in ("relative", "/no-such-directory/lock"):
            with self.assertRaises(ownership.OwnershipError):
                ownership.acquire(path)

    def test_suspended_exec_owner_blocks_replacement_then_crash_releases_lock(self):
        path = os.environ["WHATSAPP_TEST_LOCK_FILE"]
        helper = str(Path(ownership.__file__).resolve())
        env = dict(os.environ, WHATSAPP_BRIDGE_LOCK_PATH=path)
        child = subprocess.Popen(
            [
                sys.executable,
                helper,
                "exec",
                sys.executable,
                "-c",
                "import time; print('ready',flush=True); time.sleep(60)",
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self.assertEqual(child.stdout.readline().strip(), "ready")
            os.kill(child.pid, signal.SIGSTOP)
            with self.assertRaisesRegex(ownership.OwnershipError, "ownership_busy"):
                ownership.acquire(path)
            os.kill(child.pid, signal.SIGKILL)
            child.wait(timeout=5)
            fd = ownership.acquire(path)
            os.close(fd)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            child.stdout.close()
            child.stderr.close()

    def test_nonlocal_proc_filesystem_refused(self):
        with self.assertRaises(ownership.OwnershipError):
            ownership.acquire("/proc/version")

    def test_different_protected_inode_is_refused(self):
        path = os.environ["WHATSAPP_TEST_LOCK_FILE"]
        fd = ownership.acquire(path)
        try:
            with self.assertRaisesRegex(ownership.OwnershipError, "unsafe_lock_inode"):
                ownership.verify_existing(path + ".replacement", fd)
        finally:
            os.close(fd)

    def test_journal_requires_protected_matching_inode_and_append_mode(self):
        path = os.environ["WHATSAPP_TEST_LOCK_FILE"]
        lock = ownership.acquire(path)
        journal_path = path + ".journal"
        journal = os.open(journal_path, os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW)
        try:
            ownership.verify_journal(journal_path, journal, lock)
            with self.assertRaises(ownership.OwnershipError):
                ownership.verify_journal(path + ".replacement", journal, lock)
            wrong_flags = os.open(journal_path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                with self.assertRaises(ownership.OwnershipError):
                    ownership.verify_journal(journal_path, wrong_flags, lock)
            finally:
                os.close(wrong_flags)
        finally:
            os.close(journal)
            os.close(lock)

    def test_unprivileged_user_cannot_replace_lock_inode(self):
        path = os.environ["WHATSAPP_TEST_LOCK_FILE"]
        fd = ownership.acquire(path)
        try:
            with self.assertRaises(PermissionError):
                os.unlink(path)
            ownership.verify_existing(path, fd)
        finally:
            os.close(fd)


if __name__ == "__main__":
    unittest.main()
