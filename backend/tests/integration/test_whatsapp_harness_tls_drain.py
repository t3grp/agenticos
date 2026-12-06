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
    harness._certificates()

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

    server = await asyncio.start_server(accept, "127.0.0.1", 0, ssl=harness.server_context())
    harness.backend_port = server.sockets[0].getsockname()[1]

    async def after_response(request, _response):
        if unrelated_error and request.startswith(b"GET /unrelated "):
            fault_seen.set()
            raise error

    closing = None
    paused_request = None
    unrelated_request = None
    try:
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
            if unrelated_error:
                with pytest.raises(httpx.TransportError):
                    await asyncio.wait_for(unrelated_request, 5)
                with pytest.raises(BaseExceptionGroup) as failure:
                    await asyncio.wait_for(closing, 15)
                assert _contains_identity(failure.value, error)
            else:
                await asyncio.wait_for(closing, 15)
            assert not harness.connections.tasks
    finally:
        original = sys.exception()
        release.set()
        for task in (paused_request, unrelated_request, closing):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(
            *(task for task in (paused_request, unrelated_request, closing) if task is not None),
            return_exceptions=True,
        )
        failures = []
        try:
            server.close()
            await server.wait_closed()
        except BaseException as cleanup_error:
            failures.append(cleanup_error)
        if upstream_tasks:
            try:
                results = await asyncio.gather(*upstream_tasks, return_exceptions=True)
                failures.extend(result for result in results if isinstance(result, BaseException))
            except BaseException as cleanup_error:
                failures.append(cleanup_error)
        if failures:
            errors = [original, *failures] if original is not None else failures
            raise BaseExceptionGroup("synthetic upstream cleanup failed", errors) from None
