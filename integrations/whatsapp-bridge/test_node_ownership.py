"""Standalone inode and synthetic socket ownership rejection checks.

Server, signed replay and restart coverage lives in the PostgreSQL mTLS
integration suite, which uses the production verifier and replay store.
"""

import os
import select
import signal
import socket
import subprocess
import sys
import unittest
from pathlib import Path

import process_ownership as ownership


class NodeOwnershipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert os.geteuid() == 0, (
            "synthetic supervisor requires root to replace test inode"
        )
        cls.path = os.environ["WHATSAPP_TEST_LOCK_FILE"]
        cls.node = os.environ["WHATSAPP_TEST_NODE"]
        cls.bridge = str(Path(ownership.__file__).resolve().parent)

    def environment(self):
        return dict(
            os.environ,
            WHATSAPP_BRIDGE_LOCK_PATH=self.path,
            WHATSAPP_BRIDGE_JOURNAL_PATH=self.path + ".journal",
            WHATSAPP_BRIDGE_SHARED_SECRET="synthetic-test-secret-0123456789-abcdef",
            BACKEND_URL="https://127.0.0.1:1",
            WHATSAPP_BRIDGE_PORT="1",
            WHATSAPP_BRIDGE_BIND="127.0.0.1",
        )

    @staticmethod
    def drop_privileges():
        os.setgid(65534)
        os.setuid(65534)

    def start_node(self, script="server.ts", *, env=None, stdout=subprocess.DEVNULL):
        # Test-only executable and script are supplied by the synthetic fixture.
        return subprocess.Popen(  # noqa: S603
            [
                sys.executable,
                "process_ownership.py",
                "exec",
                self.node,
                "--import",
                "./quiet.ts",
                script,
            ],
            cwd=self.bridge,
            env=env or self.environment(),
            stdout=stdout,
            stderr=subprocess.PIPE,
            user=65534,
            group=65534,
            extra_groups=[],
        )

    def assert_socket_created(self, child):
        ready = bool(select.select([child.stdout], [], [], 10)[0])
        marker = child.stdout.readline().strip() if ready else b""
        if marker != b"synthetic-socket-created":
            try:
                child.wait(timeout=1 if ready else 0)
            except subprocess.TimeoutExpired:
                child.kill()
            _, stderr = child.communicate(timeout=5)
            self.assertEqual(
                marker, b"synthetic-socket-created",
                f"fixture exit={child.returncode}; stderr={stderr.decode(errors='replace')}",
            )

    def test_actual_inode_swap_after_acquisition_refuses_before_backend_or_socket(self):
        env = self.environment()
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        env["BACKEND_URL"] = f"https://127.0.0.1:{listener.getsockname()[1]}"
        baseline = self.start_node(
            "ownership_socket_fixture.ts", env=env, stdout=subprocess.PIPE
        )
        try:
            self.assert_socket_created(baseline)
            self.assertIsNone(baseline.poll())
        finally:
            if baseline.poll() is None:
                baseline.kill()
                baseline.wait(timeout=5)
            baseline.stdout.close()
            baseline.stderr.close()
        ready_r, ready_w = os.pipe()
        proceed_r, proceed_w = os.pipe()
        err_r, err_w = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.close(ready_r)
                os.close(proceed_w)
                os.close(err_r)
                os.dup2(err_w, 2)
                self.drop_privileges()
                os.chdir(self.bridge)
                fd = ownership.acquire(self.path)
                os.write(ready_w, b"1")
                os.read(proceed_r, 1)
                env["WHATSAPP_BRIDGE_OWNERSHIP_FD"] = str(fd)
                # The test supervisor executes its configured Node and fixed server fixture.
                os.execve(  # noqa: S606
                    self.node, [self.node, "--import", "./quiet.ts", "server.ts"], env
                )
            finally:
                os._exit(127)
        os.close(ready_w)
        os.close(proceed_r)
        os.close(err_w)
        try:
            self.assertTrue(
                select.select([ready_r], [], [], 10)[0], "child did not acquire lock"
            )
            self.assertEqual(os.read(ready_r, 1), b"1")
            replacement = Path(self.path + ".replacement")
            self.assertTrue(replacement.exists())
            replacement.replace(self.path)
            os.write(proceed_w, b"1")
            if not select.select([err_r], [], [], 10)[0]:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                self.fail(
                    f"inode-swap Node hung; stderr={os.read(err_r, 4096).decode(errors='replace')}"
                )
            _, status = os.waitpid(pid, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), 1)
            self.assertIn(
                b"WhatsApp bridge ownership unavailable", os.read(err_r, 4096)
            )
            self.assertFalse(
                select.select([listener], [], [], 0.3)[0],
                "replaced inode reached backend",
            )
        finally:
            os.close(ready_r)
            os.close(proceed_w)
            os.close(err_r)
            listener.close()

    def test_synthetic_socket_owns_lock_for_entire_node_lifetime(self):
        child = self.start_node(
            script="ownership_socket_fixture.ts", stdout=subprocess.PIPE
        )
        try:
            self.assert_socket_created(child)
            os.kill(child.pid, signal.SIGSTOP)
            rival = self.start_node(
                script="ownership_socket_fixture.ts", stdout=subprocess.PIPE
            )
            try:
                self.assertNotEqual(rival.wait(timeout=10), 0)
                self.assertNotIn(b"synthetic-socket-created", rival.stdout.read())
                self.assertIn(b"Bridge ownership unavailable", rival.stderr.read())
            finally:
                rival.stdout.close()
                rival.stderr.close()
            os.kill(child.pid, signal.SIGKILL)
            child.wait(timeout=5)
            replacement = self.start_node(
                script="ownership_socket_fixture.ts", stdout=subprocess.PIPE
            )
            try:
                self.assert_socket_created(replacement)
            finally:
                replacement.kill()
                replacement.wait(timeout=5)
                replacement.stdout.close()
                replacement.stderr.close()
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            child.stdout.close()
            child.stderr.close()


if __name__ == "__main__":
    unittest.main()
