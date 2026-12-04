"""Exercise the real Node entrypoint with a loopback-only synthetic backend."""

import http.server
import json
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import process_ownership as ownership


class Backend(http.server.BaseHTTPRequestHandler):
    seen = threading.Event()
    callback = threading.Event()
    authenticated = threading.Event()
    allow_callback = False

    def do_POST(self):
        self.callback.set()
        if self.path.endswith("/status") and self.allow_callback:
            self.authenticated.set()
        self.send_response(200 if self.allow_callback else 403)
        self.end_headers()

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
            WHATSAPP_BRIDGE_JOURNAL_PATH=self.path + ".journal",
            WHATSAPP_BRIDGE_SHARED_SECRET="synthetic-test-secret-0123456789-abcdef",
            BACKEND_URL=f"http://127.0.0.1:{self.backend.server_port}",
            WHATSAPP_BRIDGE_PORT=str(unused_port()),
            WHATSAPP_BRIDGE_BIND="127.0.0.1",
        )

    @staticmethod
    def drop_privileges():
        os.setgid(65534)
        os.setuid(65534)

    def start_node(self, script="server.ts", *, env=None, stdout=subprocess.DEVNULL):
        return subprocess.Popen(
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

    def test_actual_node_owner_survives_stop_and_blocks_replacement_until_killed(self):
        Backend.seen.clear()
        first = self.start_node()
        try:
            if not Backend.seen.wait(10):
                first.kill()
                first.wait(timeout=5)
                self.fail(
                    f"first Node did not reach backend; stderr={first.stderr.read().decode(errors='replace')}"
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
                if not Backend.seen.wait(10):
                    third.kill()
                    third.wait(timeout=5)
                    self.fail(
                        f"replacement Node failed; stderr={third.stderr.read().decode(errors='replace')}"
                    )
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

    def test_owned_start_unlink_death_restart_rejects_replay(self):
        account = "00000000-0000-4000-8000-0000000000a1"
        generation = "00000000-0000-4000-8000-0000000000a2"
        env = self.environment()
        secret = env["WHATSAPP_BRIDGE_SHARED_SECRET"]
        root = f"http://127.0.0.1:{env['WHATSAPP_BRIDGE_PORT']}/internal/v1"
        headers = {
            "Authorization": f"Bearer {secret}",
            "Content-Type": "application/json",
        }

        def request(path, body=None):
            data = None if body is None else json.dumps(body).encode()
            req = urllib.request.Request(root + path, data=data, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=5) as response:
                    return response.status, json.loads(response.read())
            except urllib.error.HTTPError as error:
                return error.code, json.loads(error.read())

        def boot():
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                try:
                    return request("/boot")[1]["boot_id"]
                except urllib.error.URLError:
                    time.sleep(0.05)
            self.fail("synthetic owner did not start")

        Backend.callback.clear()
        Backend.authenticated.clear()
        Backend.allow_callback = True
        first = self.start_node("synthetic_owned_start.ts", env=env)
        try:
            old_boot = boot()
            valid_account = "00000000-0000-4000-8000-0000000000a3"
            valid_generation = "00000000-0000-4000-8000-0000000000a4"
            valid_start = {
                "generation": valid_generation,
                "allowed_chats": [],
                "boot_id": old_boot,
            }
            self.assertEqual(
                request(f"/accounts/{valid_account}/start", valid_start)[0], 200
            )
            self.assertTrue(Backend.authenticated.wait(5))
            self.assertEqual(
                request(
                    f"/accounts/{valid_account}/stop",
                    {
                        "generation": valid_generation,
                        "logout": True,
                        "local_proof": True,
                        "boot_id": old_boot,
                    },
                )[0],
                200,
            )
            Backend.allow_callback = False
            Backend.callback.clear()
            approved = {
                "generation": generation,
                "allowed_chats": [],
                "boot_id": old_boot,
            }
            # Synthetic backend revocation has committed before the approved request resumes.
            self.assertEqual(request(f"/accounts/{account}/start", approved)[0], 200)
            self.assertTrue(Backend.callback.wait(5))
            status, proof = request(
                f"/accounts/{account}/stop",
                {
                    "generation": generation,
                    "logout": True,
                    "local_proof": True,
                    "boot_id": old_boot,
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(proof["closure"], "tracked_closed")
            first.kill()
            first.wait(timeout=5)
            first.stderr.close()
            second = self.start_node("synthetic_owned_start.ts", env=env)
            try:
                new_boot = boot()
                self.assertNotEqual(new_boot, old_boot)
                self.assertEqual(
                    request(f"/accounts/{account}/start", approved)[0], 409
                )
                self.assertEqual(
                    request(
                        f"/accounts/{account}/start", {**approved, "boot_id": new_boot}
                    )[0],
                    409,
                )
            finally:
                second.kill()
                second.wait(timeout=5)
                second.stderr.close()
        finally:
            Backend.allow_callback = False
            if first.poll() is None:
                first.kill()
                first.wait(timeout=5)
                first.stderr.close()

    def test_actual_inode_swap_after_acquisition_refuses_before_backend_or_socket(self):
        env = self.environment()
        Backend.seen.clear()
        baseline = self.start_node(env=env)
        try:
            if not Backend.seen.wait(10):
                baseline.kill()
                baseline.wait(timeout=5)
                self.fail(
                    f"baseline Node failed; stderr={baseline.stderr.read().decode(errors='replace')}"
                )
            self.assertIsNone(baseline.poll())
        finally:
            if baseline.poll() is None:
                baseline.kill()
                baseline.wait(timeout=5)
            baseline.stderr.close()
        ready_r, ready_w = os.pipe()
        proceed_r, proceed_w = os.pipe()
        err_r, err_w = os.pipe()
        Backend.seen.clear()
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
                os.execve(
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
            replacement = self.path + ".replacement"
            self.assertTrue(os.path.exists(replacement))
            os.replace(replacement, self.path)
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
            self.assertFalse(Backend.seen.wait(0.3), "replaced inode reached backend")
        finally:
            os.close(ready_r)
            os.close(proceed_w)
            os.close(err_r)

    def test_synthetic_socket_owns_lock_for_entire_node_lifetime(self):
        child = self.start_node(
            script="ownership_socket_fixture.ts", stdout=subprocess.PIPE
        )
        try:
            if not select.select([child.stdout], [], [], 10)[0]:
                child.kill()
                child.wait(timeout=5)
                self.fail(
                    f"socket fixture failed; stderr={child.stderr.read().decode(errors='replace')}"
                )
            self.assertEqual(
                child.stdout.readline().strip(), b"synthetic-socket-created"
            )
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
                self.assertTrue(select.select([replacement.stdout], [], [], 10)[0])
                self.assertEqual(
                    replacement.stdout.readline().strip(), b"synthetic-socket-created"
                )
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
