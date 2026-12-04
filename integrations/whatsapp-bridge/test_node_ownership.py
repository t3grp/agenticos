"""Exercise the real Node entrypoint with a loopback-only synthetic backend."""

import http.server
import os
import signal
import socket
import subprocess
import sys
import threading
import unittest
from pathlib import Path

import process_ownership as ownership


class Backend(http.server.BaseHTTPRequestHandler):
    seen = threading.Event()

    def do_GET(self):
        self.seen.set()
        body = b'{"accounts":[]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def unused_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class NodeOwnershipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert os.geteuid() == 0, (
            "synthetic supervisor requires root to replace test inode"
        )
        cls.path = os.environ["WHATSAPP_TEST_LOCK_FILE"]
        cls.node = os.environ["WHATSAPP_TEST_NODE"]
        cls.bridge = str(Path(ownership.__file__).resolve().parent)
        cls.backend = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Backend)
        cls.thread = threading.Thread(target=cls.backend.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.backend.shutdown()
        cls.backend.server_close()
        cls.thread.join()

    def environment(self):
        return dict(
            os.environ,
            WHATSAPP_BRIDGE_LOCK_PATH=self.path,
            WHATSAPP_BRIDGE_SHARED_SECRET="synthetic-test-secret-0123456789-abcdef",
            BACKEND_URL=f"http://127.0.0.1:{self.backend.server_port}",
            WHATSAPP_BRIDGE_PORT=str(unused_port()),
            WHATSAPP_BRIDGE_BIND="127.0.0.1",
        )

    @staticmethod
    def drop_privileges():
        os.setgid(65534)
        os.setuid(65534)

    def start_node(self):
        return subprocess.Popen(
            [
                sys.executable,
                "process_ownership.py",
                "exec",
                self.node,
                "--import",
                "./quiet.ts",
                "server.ts",
            ],
            cwd=self.bridge,
            env=self.environment(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            user=65534,
            group=65534,
            extra_groups=[],
        )

    def test_actual_node_owner_survives_stop_and_blocks_replacement_until_killed(self):
        Backend.seen.clear()
        first = self.start_node()
        try:
            self.assertTrue(
                Backend.seen.wait(10), "first Node did not reach synthetic backend"
            )
            self.assertIsNone(first.poll())
            os.kill(first.pid, signal.SIGSTOP)
            second = self.start_node()
            self.assertNotEqual(second.wait(timeout=10), 0)
            second.stderr.close()
            os.kill(first.pid, signal.SIGKILL)
            first.wait(timeout=5)
            Backend.seen.clear()
            third = self.start_node()
            try:
                self.assertTrue(Backend.seen.wait(10), "replacement Node did not start")
                self.assertIsNone(third.poll())
            finally:
                third.kill()
                third.wait(timeout=5)
                third.stderr.close()
        finally:
            if first.poll() is None:
                first.kill()
                first.wait(timeout=5)
            first.stderr.close()

    def test_actual_inode_swap_after_acquisition_refuses_before_backend_or_socket(self):
        ready_r, ready_w = os.pipe()
        proceed_r, proceed_w = os.pipe()
        Backend.seen.clear()
        pid = os.fork()
        if pid == 0:
            try:
                os.close(ready_r)
                os.close(proceed_w)
                self.drop_privileges()
                os.chdir(self.bridge)
                fd = ownership.acquire(self.path)
                os.write(ready_w, b"1")
                os.read(proceed_r, 1)
                env = self.environment()
                env["WHATSAPP_BRIDGE_OWNERSHIP_FD"] = str(fd)
                os.execve(
                    self.node, [self.node, "--import", "./quiet.ts", "server.ts"], env
                )
            finally:
                os._exit(127)
        os.close(ready_w)
        os.close(proceed_r)
        try:
            self.assertEqual(os.read(ready_r, 1), b"1")
            replacement = self.path + ".replacement"
            self.assertTrue(os.path.exists(replacement))
            os.replace(replacement, self.path)
            os.write(proceed_w, b"1")
            _, status = os.waitpid(pid, 0)
            self.assertNotEqual(os.waitstatus_to_exitcode(status), 0)
            self.assertFalse(Backend.seen.wait(0.3), "replaced inode reached backend")
        finally:
            os.close(ready_r)
            os.close(proceed_w)


if __name__ == "__main__":
    unittest.main()
