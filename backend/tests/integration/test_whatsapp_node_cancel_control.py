"""Synthetic Node backendClient controls against a loopback mTLS server."""

import asyncio
import os
import sys
import traceback
from pathlib import Path

import pytest

from tests.integration.proxy_task_ownership import read_http_message
from tests.integration.test_whatsapp_harness_tls_drain import _finish_tasks
from tests.integration.whatsapp_signed_harness import SignedMtlsHarness, SyntheticEvents

pytestmark = [pytest.mark.anyio, pytest.mark.security]


@pytest.mark.skipif(
    not os.environ.get("WHATSAPP_COMBINED_LOCK") or not os.environ.get("WHATSAPP_COMBINED_NODE"),
    reason="requires the isolated public Node fixture",
)
@pytest.mark.parametrize("mode", ["cancel", "kill", "read", "reset"])
async def test_real_node_backend_client_mtls_controls(monkeypatch, mode, record_property):
    fixture = Path(os.environ["WHATSAPP_COMBINED_LOCK"]).parent
    assert fixture == Path("/bridge-ownership-proof")
    node = os.environ["WHATSAPP_COMBINED_NODE"]
    harness = SignedMtlsHarness(monkeypatch, None, "synthetic-only")
    events = SyntheticEvents()
    headers_sent, release = asyncio.Event(), asyncio.Event()
    server_tasks = set()
    process = None
    server = None
    observed = set()
    server_errors = []

    async def serve(reader, writer):
        events.add("request-start", 1)
        try:
            await read_http_message(reader)
            if mode == "reset":
                writer.transport.abort()
                return
            payload = b'{"synthetic":true}'
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 18\r\nConnection: close\r\n\r\n")
            await writer.drain()
            events.add("response-headers-sent", 1)
            headers_sent.set()
            await release.wait()
            writer.write(payload)
            await writer.drain()
        except (ConnectionResetError, BrokenPipeError) as error:
            events.add("drain-error", 1)
            server_errors.append(error)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionResetError, BrokenPipeError) as error:
                server_errors.append(error)

    def accept(reader, writer):
        server_tasks.add(asyncio.create_task(serve(reader, writer)))

    async def line():
        assert process is not None and process.stdout is not None
        return await asyncio.wait_for(process.stdout.readline(), 5)

    try:
        harness._certificates()
        server = await asyncio.start_server(accept, "127.0.0.1", 0, ssl=harness.server_context())
        port = server.sockets[0].getsockname()[1]
        env = {"PATH": "/usr/bin:/bin", "WHATSAPP_TEST_ORIGIN": f"https://127.0.0.1:{port}"}
        env.update(dict(item.split("=", 1) for item in harness.node_environment()))
        process = await asyncio.create_subprocess_exec(
            node, "--import", "./quiet.ts", "synthetic_mtls_cancel_probe.ts", mode,
            cwd=str(fixture), env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        if mode == "reset":
            assert await line() == b"call-failed\n"
            assert await asyncio.wait_for(process.wait(), 5) == 1
        else:
            await asyncio.wait_for(headers_sent.wait(), 5)
            if mode in {"cancel", "kill"}:
                assert await line() == b"cancel-entered\n"
                events.add("node-cancel-entered", 1)
                if mode == "kill":
                    events.add("child-kill-requested")
                    process.kill()
                    await asyncio.wait_for(process.wait(), 5)
                    events.add("child-kill-completed")
                    assert process.returncode == -9
                else:
                    assert process.stdin is not None
                    process.stdin.write(b"continue\n")
                    await process.stdin.drain()
                    assert await line() == b"cancel-invoked\n"
                    events.add("node-cancel-invoked", 1)
                    assert await line() == b"cancel-completed\n"
                    events.add("node-cancel-completed", 1)
                    assert await line() == b"callback-completed\n"
                    assert await asyncio.wait_for(process.wait(), 5) == 0
            else:
                release.set()
                assert await line() == b"read-completed\n"
                assert await asyncio.wait_for(process.wait(), 5) == 0
            release.set()
        failures = await _finish_tasks(server_tasks, grace=5)
        observed.update(server_tasks)
        if failures:
            raise BaseExceptionGroup("synthetic mTLS server failed", failures)
        assert all(
            isinstance(error, (ConnectionResetError, BrokenPipeError)) for error in server_errors
        )
        if server_errors:
            record_property(
                "synthetic_server_errors",
                "\n".join("".join(traceback.format_exception(error)) for error in server_errors),
            )
        if mode == "read":
            assert not server_errors
        if mode in {"cancel", "kill"}:
            names = [entry[2] for entry in events.events]
            expected = "node-cancel-completed" if mode == "cancel" else "child-kill-completed"
            assert names.index("response-headers-sent") < names.index("node-cancel-entered")
            assert names.index("node-cancel-entered") < names.index(expected)
            assert all(error.__traceback__ is not None for error in server_errors)
    finally:
        original = sys.exception()
        release.set()
        failures = []
        if process is not None and process.returncode is None:
            process.kill()
            try:
                await asyncio.wait_for(process.wait(), 5)
            except BaseException as error:
                failures.append(error)
        if server is not None:
            server.close()
            waiter = asyncio.create_task(server.wait_closed())
            failures.extend(await _finish_tasks({waiter}, grace=2))
        failures.extend(await _finish_tasks(server_tasks - observed, grace=2))
        try:
            await harness.close()
        except BaseException as error:
            failures.append(error)
        if original is not None:
            failures.extend(server_errors)
        if failures:
            errors = [original, *failures] if original is not None else failures
            group = BaseExceptionGroup("synthetic Node control cleanup failed", errors)
            events.note(group)
            raise group from None
        if original is not None:
            events.note(original)
