"""Synthetic Node backendClient controls against a loopback mTLS server."""

import asyncio
import os
import sys
import traceback
from pathlib import Path

import pytest

from tests.integration.proxy_task_ownership import read_http_message
from tests.integration.whatsapp_signed_harness import SignedMtlsHarness, SyntheticEvents

pytestmark = [pytest.mark.anyio, pytest.mark.security]


async def close_bound_writer(state, writer, armed_identity, records):
    """Record only an armed connection's original wait_closed reset."""
    original = sys.exception()
    failures = []
    try:
        writer.close()
    except BaseException as error:
        failures.append(("close", error))
    try:
        async with asyncio.timeout(2):
            await writer.wait_closed()
    except BaseException as error:
        failures.append(("wait_closed", error))
    identity = state.get("identity")
    if (
        original is None
        and len(failures) == 1
        and failures[0][0] == "wait_closed"
        and type(failures[0][1]) is ConnectionResetError
        and armed_identity is not None
        and identity == armed_identity
        and identity.operation in {"node-cancel", "node-kill"}
        and not records
    ):
        records.append((identity, "wait_closed", failures[0][1]))
        return
    if failures:
        errors = ([original] if original is not None else []) + [error for _, error in failures]
        if len(errors) == 1:
            raise errors[0]
        raise BaseExceptionGroup("forward and close failed", errors) from None


async def test_close_bound_writer_records_exact_owned_reset():
    from tests.integration.whatsapp_signed_harness import OneShotIdentity

    identity = OneShotIdentity("node-kill", "owned")
    reset = ConnectionResetError("synthetic close reset")

    class Writer:
        def close(self):
            pass

        async def wait_closed(self):
            raise reset

    records = []
    await close_bound_writer({"identity": identity}, Writer(), identity, records)
    assert records == [(identity, "wait_closed", reset)]
    assert reset.__traceback__ is not None
    with pytest.raises(ConnectionResetError) as raised:
        await close_bound_writer({"identity": identity}, Writer(), identity, records)
    assert raised.value is reset
    assert len(records) == 1


async def test_close_bound_writer_preserves_close_and_wait_failures():
    from tests.integration.whatsapp_signed_harness import OneShotIdentity

    identity = OneShotIdentity("node-cancel", "owned")
    close_error = RuntimeError("synthetic close failure")
    wait_error = ConnectionResetError("synthetic wait failure")

    class Writer:
        def close(self):
            raise close_error

        async def wait_closed(self):
            raise wait_error

    records = []
    with pytest.raises(BaseExceptionGroup) as raised:
        await close_bound_writer({"identity": identity}, Writer(), identity, records)
    assert raised.value.exceptions == (close_error, wait_error)
    assert close_error.__traceback__ is not None
    assert wait_error.__traceback__ is not None
    assert not records


@pytest.mark.parametrize("kind", ["other_connection", "other_operation", "forward_and_close"])
async def test_close_bound_writer_rejects_unrelated_or_combined_errors(kind):
    from tests.integration.whatsapp_signed_harness import OneShotIdentity

    armed = OneShotIdentity("node-cancel", "owned")
    current = (
        OneShotIdentity("node-cancel", "other")
        if kind == "other_connection"
        else OneShotIdentity("node-read", "owned")
        if kind == "other_operation"
        else armed
    )
    reset = ConnectionResetError("synthetic close reset")

    class Writer:
        def close(self):
            pass

        async def wait_closed(self):
            raise reset

    records = []
    if kind == "forward_and_close":
        forward = RuntimeError("synthetic forwarding failure")
        with pytest.raises(BaseExceptionGroup) as raised:
            try:
                raise forward
            finally:
                await close_bound_writer({"identity": current}, Writer(), armed, records)
        assert raised.value.exceptions == (forward, reset)
    else:
        with pytest.raises(ConnectionResetError) as raised:
            await close_bound_writer({"identity": current}, Writer(), armed, records)
        assert raised.value is reset
    assert not records
    assert reset.__traceback__ is not None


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
    process = None
    server_errors = []
    armed_identity = None

    async def serve(reader, writer, state):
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
        except (
            ConnectionResetError,
            BrokenPipeError,
        ):
            events.add("drain-error", 1)
            raise

    async def close_writer(state, writer):
        await close_bound_writer(state, writer, armed_identity, server_errors)

    async def line():
        assert process is not None and process.stdout is not None
        return await asyncio.wait_for(process.stdout.readline(), 5)

    try:
        harness._certificates()
        origin, state = await harness.start_one_shot(
            f"node-{mode}", serve, close_writer=close_writer
        )
        env = {"PATH": "/usr/bin:/bin", "WHATSAPP_TEST_ORIGIN": origin}
        env.update(dict(item.split("=", 1) for item in harness.node_environment()))
        process = await asyncio.create_subprocess_exec(
            node,
            "--import",
            "./quiet.ts",
            "synthetic_mtls_cancel_probe.ts",
            mode,
            cwd=str(fixture),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        if mode == "reset":
            assert await line() == b"call-failed\n"
            assert await asyncio.wait_for(process.wait(), 5) == 1
        else:
            await asyncio.wait_for(headers_sent.wait(), 5)
            if mode in {"cancel", "kill"}:
                assert await line() == b"cancel-entered\n"
                events.add("node-cancel-entered", 1)
                armed_identity = state["identity"]
                assert armed_identity is not None and armed_identity.operation == f"node-{mode}"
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
        await harness.connections.drain()
        assert state["accepted"] == 1
        if server_errors:
            assert len(server_errors) == 1 and mode in {"cancel", "kill"}
            identity, stage, error = server_errors[0]
            assert identity == armed_identity and stage == "wait_closed"
            assert error.__traceback__ is not None
            record_property("synthetic_server_error", "".join(traceback.format_exception(error)))
        if mode in {"cancel", "kill"}:
            names = [entry[2] for entry in events.events]
            expected = "node-cancel-completed" if mode == "cancel" else "child-kill-completed"
            assert names.index("response-headers-sent") < names.index("node-cancel-entered")
            assert names.index("node-cancel-entered") < names.index(expected)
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
        try:
            await harness.close()
        except BaseException as error:
            failures.append(error)
        if failures:
            errors = [original, *failures] if original is not None else failures
            group = BaseExceptionGroup("synthetic Node control cleanup failed", errors)
            events.note(group)
            raise group from None
        if original is not None:
            events.note(original)
