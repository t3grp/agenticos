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
