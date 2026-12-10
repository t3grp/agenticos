"""Synthetic mTLS proof for draining an accepted backend response on close."""

import asyncio
import ssl
import sys

import httpx
import pytest

from tests.integration.proxy_task_ownership import ProxyTasks
from tests.integration.whatsapp_signed_harness import SignedMtlsHarness

pytestmark = [pytest.mark.anyio, pytest.mark.security]


def _contains_identity(error, target):
    if error is target:
        return True
    return isinstance(error, BaseExceptionGroup) and any(
        _contains_identity(child, target) for child in error.exceptions
    )


async def _finish_tasks(tasks, *, grace):
    """Bound the drain and cancellation of tasks owned by this test."""
    if not tasks:
        return []
    failures = []
    try:
        done, pending = await asyncio.wait(tasks, timeout=grace)
    except BaseException as error:
        failures.append(error)
        done = {task for task in tasks if task.done()}
        pending = set(tasks) - done
    owned_cancels = {}
    for task in pending:
        if task.cancel():
            owned_cancels[task] = 1
    if pending:
        try:
            more_done, pending = await asyncio.wait(pending, timeout=2)
            done |= more_done
        except BaseException as error:
            failures.append(error)
            more_done = {task for task in pending if task.done()}
            done |= more_done
            pending -= more_done
    for task in done:
        try:
            task.result()
        except asyncio.CancelledError as error:
            if task.cancelling() > owned_cancels.get(task, 0):
                failures.append(error)
        except BaseException as error:
            failures.append(error)
    if pending:
        failures.append(TimeoutError("synthetic owned tasks resisted cancellation"))
    return failures


async def _teardown(harness, server, upstream_tasks, closing, requests, observed, original):
    """Always attempt harness close and report primary plus bounded cleanup errors."""
    failures = []
    if closing is None:
        closing = asyncio.create_task(harness.close())
    if closing not in observed:
        try:
            failures.extend(await _finish_tasks({closing}, grace=15))
        except BaseException as error:
            failures.append(error)
    try:
        failures.extend(await _finish_tasks(set(requests) - observed, grace=0))
    except BaseException as error:
        failures.append(error)
    if server is not None:
        try:
            server.close()
            waiter = asyncio.create_task(server.wait_closed())
            failures.extend(await _finish_tasks({waiter}, grace=2))
        except BaseException as error:
            failures.append(error)
    try:
        failures.extend(await _finish_tasks(set(upstream_tasks), grace=2))
    except BaseException as error:
        failures.append(error)
    failures = [error for error in failures if error is not original]
    if failures:
        errors = [original, *failures] if original is not None else failures
        raise BaseExceptionGroup("synthetic test cleanup failed", errors) from None


@pytest.mark.parametrize("unrelated_error", [False, True])
async def test_real_mtls_close_waits_for_upstream_response(monkeypatch, unrelated_error):
    """Pause one real TLS response; another operation's failure stays visible."""
    paused, release, drain_started, fault_seen = (asyncio.Event() for _ in range(4))
    error = ssl.SSLError("synthetic unrelated TLS fault")
    upstream_tasks = set()

    class ObservedProxyTasks(ProxyTasks):
        async def drain(self):
            drain_started.set()
            await super().drain()

    harness = SignedMtlsHarness(monkeypatch, None, "synthetic-only")
    harness.connections = ObservedProxyTasks()

    async def upstream(reader, writer):
        try:
            request = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            if request.startswith(b"GET /paused "):
                paused.set()
                await release.wait()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    def accept(reader, writer):
        task = asyncio.create_task(upstream(reader, writer))
        upstream_tasks.add(task)

    async def after_response(request, _response):
        if unrelated_error and request.startswith(b"GET /unrelated "):
            fault_seen.set()
            raise error

    closing = None
    paused_request = None
    unrelated_request = None
    server = None
    observed = set()
    try:
        harness._certificates()
        server = await asyncio.start_server(accept, "127.0.0.1", 0, ssl=harness.server_context())
        harness.backend_port = server.sockets[0].getsockname()[1]
        await harness.start_backend_pause_proxy(after_response)
        origin = f"https://127.0.0.1:{harness.backend_port}"
        async with httpx.AsyncClient(
            verify=harness.client_context(), trust_env=False, timeout=15
        ) as client:
            paused_request = asyncio.create_task(client.get(f"{origin}/paused"))
            await asyncio.wait_for(paused.wait(), 5)
            if unrelated_error:
                unrelated_request = asyncio.create_task(client.get(f"{origin}/unrelated"))
                await asyncio.wait_for(fault_seen.wait(), 5)
            closing = asyncio.create_task(harness.close())
            await asyncio.wait_for(drain_started.wait(), 5)
            assert not closing.done()
            release.set()
            assert (await asyncio.wait_for(paused_request, 5)).text == "OK"
            observed.add(paused_request)
            if unrelated_error:
                with pytest.raises(httpx.TransportError):
                    await asyncio.wait_for(unrelated_request, 5)
                observed.add(unrelated_request)
                with pytest.raises(BaseExceptionGroup) as failure:
                    await asyncio.wait_for(closing, 15)
                observed.add(closing)
                assert _contains_identity(failure.value, error)
            else:
                await asyncio.wait_for(closing, 15)
                observed.add(closing)
            assert not harness.connections.tasks
    finally:
        original = sys.exception()
        release.set()
        requests = [task for task in (paused_request, unrelated_request) if task is not None]
        await _teardown(harness, server, upstream_tasks, closing, requests, observed, original)


async def test_early_failure_closes_proxy_and_synthetic_certificates(monkeypatch):
    harness = SignedMtlsHarness(monkeypatch, None, "synthetic-only")
    upstream = None
    original = ValueError("synthetic early failure")
    directory = harness.directory
    proxy = None
    try:
        with pytest.raises(ValueError) as failure:
            try:
                harness._certificates()
                upstream = await asyncio.start_server(
                    lambda _reader, writer: writer.close(),
                    "127.0.0.1",
                    0,
                    ssl=harness.server_context(),
                )
                harness.backend_port = upstream.sockets[0].getsockname()[1]
                await harness.start_backend_pause_proxy(lambda *_args: None)
                proxy = harness.backend_proxy
                raise original
            finally:
                await _teardown(harness, upstream, set(), None, [], set(), sys.exception())
        assert failure.value is original
        assert proxy is not None and not proxy.is_serving()
        assert not directory.exists() and not harness.connections.tasks
    finally:
        if upstream is not None:
            upstream.close()


async def test_early_failure_preserves_harness_cleanup_error():
    primary = ValueError("synthetic primary failure")
    cleanup = OSError("synthetic harness close failure")

    class FailingHarness:
        async def close(self):
            raise cleanup

    with pytest.raises(BaseExceptionGroup) as failure:
        try:
            raise primary
        finally:
            await _teardown(FailingHarness(), None, set(), None, [], set(), sys.exception())
    assert _contains_identity(failure.value, primary)
    assert _contains_identity(failure.value, cleanup)


def test_combined_cleanup_reports_nested_members_and_primary_tracebacks():
    import traceback

    from tests.integration.test_whatsapp_personal_combined_fence import (
        _raise_cleanup_errors,
        _record_cleanup_error,
    )

    def raise_example(error):
        raise error

    try:
        raise_example(ValueError("synthetic primary failure"))
    except ValueError as error:
        primary = error
    try:
        raise_example(OSError("synthetic nested TLS failure"))
    except OSError as error:
        nested = error
    group = ExceptionGroup("synthetic inner cleanup", [nested])
    failures = []
    _record_cleanup_error(failures, "synthetic mTLS harness", group)
    with pytest.raises(BaseExceptionGroup) as raised:
        _raise_cleanup_errors(failures, primary)
    assert raised.value.exceptions == (primary, group)
    assert group.exceptions == (nested,)
    output = "".join(traceback.format_exception(raised.value))
    assert "synthetic primary failure" in output
    assert "synthetic nested TLS failure" in output
    assert "synthetic cleanup step: synthetic mTLS harness" in output
    assert output.count("raise error") == 2


def test_backend_delivery_note_is_scoped_and_excludes_request_data():
    from tests.integration.whatsapp_signed_harness import _note_backend_delivery_error

    error = ConnectionResetError("synthetic reset")
    head = b"POST /private/sensitive-id/recovery-admission?secret=value HTTP/1.1\r\nX: private\r\n"
    _note_backend_delivery_error(error, head, "owner-ready", "intentional-child-kill", 7)
    [note] = error.__notes__
    assert "sequence=7 operation=recovery-admission" in note
    assert "request_phase=owner-ready error_phase=intentional-child-kill" in note
    assert "backend_response_read=True downstream_drain_complete=False" in note
    assert all(value not in note for value in ("sensitive-id", "secret", "private"))
    other = ConnectionResetError("synthetic reset")
    _note_backend_delivery_error(other, b"GET /secret/path HTTP/1.1\r\n", "private", "private", 8)
    assert "operation=other request_phase=other error_phase=other" in other.__notes__[0]
    assert "secret" not in other.__notes__[0] and "private" not in other.__notes__[0]


def test_combined_cleanup_sites_preserve_exception_objects():
    import ast
    from pathlib import Path

    path = Path(__file__).with_name("test_whatsapp_personal_combined_fence.py")
    tree = ast.parse(path.read_text())
    names = {
        "test_paused_owned_start_unlink_closure_death_restart",
        "test_real_admission_http_lost_response_writes_fake_socket_once",
        "test_recovery_admission_unlink_restart_and_fresh_generation",
    }
    functions = [
        node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name in names
    ]
    assert {node.name for node in functions} == names
    for function in functions:
        cleanups = [
            node.finalbody
            for node in ast.walk(function)
            if isinstance(node, ast.Try) and node.finalbody
        ]
        owning = [body for body in cleanups if "_raise_cleanup_errors(" in ast.unparse(body)]
        assert len(owning) == 1
        source = ast.unparse(owning[0])
        assert "_record_cleanup_error(" in source and "pytest.fail(" not in source
        assert "type(exc).__name__" not in source


@pytest.mark.parametrize("cause", ["body-cancel", "child-kill"])
async def test_ordered_events_distinguish_synthetic_cancel_and_kill_barriers(cause):
    from tests.integration.whatsapp_signed_harness import SyntheticEvents

    events = SyntheticEvents()
    response_ready, release = asyncio.Event(), asyncio.Event()
    original = ConnectionResetError("synthetic downstream reset")

    async def proxy():
        events.add("request-start", 1)
        events.add("response-read", 1)
        response_ready.set()
        await release.wait()
        events.add("drain-error", 1)
        raise original

    task = asyncio.create_task(proxy())
    try:
        await asyncio.wait_for(response_ready.wait(), 2)
        if cause == "body-cancel":
            events.add("client-close")
        else:
            events.add("child-kill-requested")
            events.add("child-kill-completed")
        release.set()
        with pytest.raises(ConnectionResetError) as failure:
            await asyncio.wait_for(task, 2)
        assert failure.value is original
        events.note(failure.value)
        names = [entry[2] for entry in events.events]
        expected = "client-close" if cause == "body-cancel" else "child-kill-completed"
        assert names.index("response-read") < names.index(expected) < names.index("drain-error")
        assert [row[0] for row in events.events] == list(range(1, len(events.events) + 1))
        assert all(a[1] <= b[1] for a, b in zip(events.events, list(events.events)[1:]))
        assert expected in failure.value.__notes__[0]
    finally:
        release.set()
        if not task.done():
            task.cancel()
        done, _ = await asyncio.wait({task}, timeout=2)
        assert done, "synthetic control did not settle"


def test_ordered_events_are_bounded_and_reject_unapproved_content():
    from tests.integration.whatsapp_signed_harness import SyntheticEvents

    events = SyntheticEvents()
    for _ in range(130):
        events.add("request-start", 1)
    assert len(events.events) == 128 and events.events[0][0] == 3
    with pytest.raises(ValueError):
        events.add("private request path")
