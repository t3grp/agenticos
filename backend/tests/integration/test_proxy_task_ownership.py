"""Negative proofs for synthetic proxy failure ownership."""

import asyncio
import errno
import ssl
from types import SimpleNamespace

import pytest

from tests.integration.proxy_task_ownership import (
    ProxyTasks,
    PumpDrainTimeout,
    ResponseObservation,
    RouteFirstSend,
    accept_boot_refusal,
    close_one_shot_writer,
    close_writers_preserving_error,
    pump_both,
    read_http_message,
    response_has_explicit_boundary,
)

pytestmark = pytest.mark.anyio


def state(operation, outcome=None):
    return {"identity": SimpleNamespace(operation=operation), "outcome": outcome}


class Writer:
    def __init__(self, close_error=None):
        self.close_error = close_error
        self.closed = False

    def close(self):
        self.closed = True

    async def wait_closed(self):
        if self.close_error:
            raise self.close_error


@pytest.mark.parametrize("error_type", [ConnectionRefusedError, ConnectionResetError])
async def test_unexpected_connection_failure_is_surfaced(error_type):
    owner = ProxyTasks()

    async def forward(_reader, _writer):
        raise error_type("synthetic")

    owner.start(None, Writer(), forward)
    await asyncio.gather(*owner.tasks, return_exceptions=True)
    with pytest.raises(ExceptionGroup) as failure:
        await owner.close()
    assert isinstance(failure.value.exceptions[0], error_type)
    assert not owner.tasks


@pytest.mark.parametrize("stage,code", [("copy", errno.ECONNREFUSED), ("connect", errno.EACCES)])
async def test_boot_refusal_rejects_wrong_stage_or_errno(stage, code):
    with pytest.raises(ConnectionRefusedError):
        accept_boot_refusal(state("boot-probe"), stage, ConnectionRefusedError(code, "synthetic"))


async def test_clean_drop_and_unrelated_close_errors():
    drop = state("first-send-drop", "response-omitted")
    writer = Writer()
    await close_one_shot_writer(drop, writer)
    assert writer.closed and "downstream_reset" not in drop
    with pytest.raises(ConnectionResetError):
        await close_one_shot_writer(
            state("owner-ready"), Writer(ConnectionResetError("unexpected"))
        )
    with pytest.raises(OSError):
        await close_one_shot_writer(drop, Writer(OSError("unrelated")))
    await close_one_shot_writer(drop, Writer(ConnectionResetError("expected")))
    identity, stage, error = drop["downstream_reset"]
    assert identity == drop["identity"] and stage == "wait_closed"
    assert isinstance(error, ConnectionResetError) and str(error) == "expected"
    with pytest.raises(ConnectionResetError):
        await close_one_shot_writer(drop, Writer(ConnectionResetError("extra")))


async def test_only_first_send_is_redirected():
    calls = []

    async def original(*args):
        calls.append(args)

    route = RouteFirstSend(original, "drop")
    for operation in ("start", "send", "send", "stop"):
        await route(None, None, "strict", 1, 2, 3, operation, {"same": True})
    assert [call[2] for call in calls] == ["strict", "drop", "strict", "strict"]
    assert [call[6] for call in calls] == ["start", "send", "send", "stop"]
    assert all(call[7] == {"same": True} for call in calls)
    assert route.redirects == 1


async def test_cancel_before_send_leaves_drop_for_first_send():
    calls = []

    async def original(*args):
        calls.append(args)

    route = RouteFirstSend(original, "drop")
    ready = asyncio.Event()

    async def request():
        ready.set()
        await asyncio.Event().wait()
        await route(None, None, "strict", 1, 2, 3, "send", {})

    task = asyncio.create_task(request())
    await ready.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert route.redirects == 0 and not calls
    await route(None, None, "strict", 1, 2, 3, "send", {})
    assert calls[0][2] == "drop" and route.redirects == 1


async def test_cancel_during_send_does_not_redirect_unrelated_operations():
    calls = []
    entered = asyncio.Event()

    async def original(*args):
        calls.append(args)
        if args[6] == "send" and args[2] == "drop":
            entered.set()
            await asyncio.Event().wait()

    route = RouteFirstSend(original, "drop")
    task = asyncio.create_task(route(None, None, "strict", 1, 2, 3, "send", {}))
    await entered.wait()
    await route(None, None, "strict", 1, 2, 3, "stop", {})
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await route(None, None, "strict", 1, 2, 3, "send", {})
    assert [(call[6], call[2]) for call in calls] == [
        ("send", "drop"),
        ("stop", "strict"),
        ("send", "strict"),
    ]
    assert route.redirects == 1


async def test_late_reset_stays_bound_to_original_connection():
    first = state("first-send-drop", "response-omitted")
    unrelated = state("owner-ready")
    expected = ConnectionResetError("original drop")
    unexpected = ConnectionResetError("unrelated reset")
    with pytest.raises(ConnectionResetError) as failure:
        await close_one_shot_writer(unrelated, Writer(unexpected))
    assert failure.value is unexpected
    await close_one_shot_writer(first, Writer(expected))
    assert first["downstream_reset"] == (first["identity"], "wait_closed", expected)
    assert "downstream_reset" not in unrelated


async def test_one_shot_rejects_extra_accept(monkeypatch):
    from tests.integration.whatsapp_signed_harness import SignedMtlsHarness

    class Socket:
        def getsockname(self):
            return ("127.0.0.1", 1234)

    class Server:
        sockets = [Socket()]

        def close(self):
            pass

    callback = None

    async def start_server(handler, *_args, **_kwargs):
        nonlocal callback
        callback = handler
        return Server()

    monkeypatch.setattr(asyncio, "start_server", start_server)
    harness = SimpleNamespace(connections=ProxyTasks(), one_shots=[], server_context=lambda: None)

    async def handler(_reader, _writer, result):
        result["outcome"] = "complete"

    _, result = await SignedMtlsHarness.start_one_shot(harness, "test", handler)
    callback(None, Writer())
    callback(None, Writer())
    with pytest.raises(ExceptionGroup) as failure:
        await harness.connections.drain()
    assert any(isinstance(error, AssertionError) for error in failure.value.exceptions)
    assert result["accepted"] == 2 and result["outcome"] == "complete"
    assert not harness.connections.tasks


async def test_forward_and_close_errors_are_both_preserved():
    upstream = Writer(close_error=ConnectionResetError("close"))
    downstream = Writer()
    with pytest.raises(ExceptionGroup) as failure:
        try:
            raise ValueError("forward")
        finally:
            await close_writers_preserving_error(upstream, downstream)
    assert [type(error) for error in failure.value.exceptions] == [ValueError, ConnectionResetError]
    assert upstream.closed and downstream.closed


async def test_completed_downstream_reset_is_scoped_to_that_writer():
    downstream = Writer(ConnectionResetError("downstream"))
    await close_writers_preserving_error(Writer(), downstream, completed_downstream=downstream)
    assert downstream.closed
    with pytest.raises(ConnectionResetError):
        await close_writers_preserving_error(Writer(ConnectionResetError("upstream")), Writer())


async def test_completed_downstream_close_call_reset_is_never_suppressed():
    class CloseFails(Writer):
        def close(self):
            self.closed = True
            raise ConnectionResetError("close call")

    downstream = CloseFails()
    with pytest.raises(ConnectionResetError, match="close call"):
        await close_writers_preserving_error(Writer(), downstream, completed_downstream=downstream)
    assert downstream.closed
    drop = state("first-send-drop", "response-omitted")
    with pytest.raises(ConnectionResetError, match="close call"):
        await close_one_shot_writer(drop, CloseFails())


async def test_peer_close_before_response_completion_is_not_suppressed():
    downstream = Writer(ConnectionResetError("early"))
    with pytest.raises(BaseExceptionGroup) as failure:
        try:
            raise BrokenPipeError("peer closed before response drain")
        finally:
            await close_writers_preserving_error(downstream)
    assert {type(error) for error in failure.value.exceptions} == {
        BrokenPipeError,
        ConnectionResetError,
    }


async def test_truncated_response_cannot_be_marked_complete():
    reader = asyncio.StreamReader()
    reader.feed_data(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nab")
    reader.feed_eof()
    downstream = Writer(ConnectionResetError("close"))
    complete = False
    with pytest.raises(BaseExceptionGroup) as failure:
        try:
            await read_http_message(reader)
            complete = True
        finally:
            await close_writers_preserving_error(
                downstream, completed_downstream=downstream if complete else None
            )
    assert {type(error) for error in failure.value.exceptions} == {
        asyncio.IncompleteReadError,
        ConnectionResetError,
    }


def test_ambiguous_or_unframed_response_is_not_complete():
    assert not response_has_explicit_boundary(b"HTTP/1.1 200 OK\r\n\r\n")
    assert not response_has_explicit_boundary(
        b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\nTransfer-Encoding: chunked\r\n\r\n"
    )


@pytest.mark.parametrize(
    "body",
    [
        b"1\r\naXX0\r\n\r\n",
        b"1\r\n",
        b"z\r\na\r\n",
        b"0\r\ninvalid\r\n\r\n",
        b"0\r\nX-Test: ok\r\n",
    ],
)
async def test_malformed_or_truncated_chunked_response_cannot_allow_reset(body):
    reader = asyncio.StreamReader()
    head = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
    reader.feed_data(head + body)
    reader.feed_eof()
    downstream = Writer(ConnectionResetError("close"))
    complete = False
    with pytest.raises(BaseExceptionGroup):
        try:
            response_head, _ = await read_http_message(reader, response=True)
            complete = response_has_explicit_boundary(response_head)
        finally:
            await close_writers_preserving_error(
                downstream, completed_downstream=downstream if complete else None
            )
    assert not complete


async def test_valid_multichunk_response_with_trailers_preserves_wire_bytes():
    reader = asyncio.StreamReader()
    head = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
    wire = b"2\r\nok\r\n3;synthetic=1\r\nyes\r\n0\r\nX-Test: value\r\n\r\n"
    reader.feed_data(head + wire)
    reader.feed_eof()
    actual_head, body = await read_http_message(reader, response=True)
    assert actual_head == head and body == wire
    assert response_has_explicit_boundary(actual_head)


async def test_upstream_and_downstream_close_errors_are_both_preserved():
    upstream = Writer(OSError("upstream"))
    downstream = Writer(ConnectionResetError("downstream"))
    with pytest.raises(ExceptionGroup) as failure:
        await close_writers_preserving_error(upstream, downstream, completed_downstream=downstream)
    assert [type(error) for error in failure.value.exceptions] == [OSError, ConnectionResetError]


async def test_close_failure_notes_identify_role_and_completion():
    upstream = Writer(OSError("synthetic"))
    downstream = Writer(ConnectionResetError("synthetic"))
    with pytest.raises(ExceptionGroup) as failure:
        await close_writers_preserving_error(
            upstream,
            downstream,
            diagnostic_roles=((upstream, "upstream"), (downstream, "downstream")),
            response_complete=False,
        )
    assert failure.value.exceptions[0].__notes__ == [
        "synthetic writer_role=upstream response_complete=False"
    ]
    assert failure.value.exceptions[1].__notes__ == [
        "synthetic writer_role=downstream response_complete=False"
    ]


async def test_close_failure_notes_include_only_allowlisted_observation():
    downstream = Writer(ConnectionResetError("synthetic"))
    observation = ResponseObservation("chunked", framed_read=True, drained=True, complete=False)
    with pytest.raises(ConnectionResetError) as failure:
        await close_writers_preserving_error(
            downstream,
            diagnostic_roles=((downstream, "downstream"),),
            response_complete=False,
            observation=observation,
        )
    assert failure.value.__notes__ == [
        "synthetic writer_role=downstream response_complete=False",
        "synthetic framing=chunked framed_read=True drained=True",
    ]
    with pytest.raises(ValueError):
        ResponseObservation("unexpected", framed_read=True, drained=True, complete=False)


async def test_successful_framed_response_allows_only_completed_downstream_close():
    reader = asyncio.StreamReader()
    reader.feed_data(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
    reader.feed_eof()
    head, body = await read_http_message(reader)
    assert body == b"ok" and response_has_explicit_boundary(head)
    downstream = Writer(ConnectionResetError("close"))
    await close_writers_preserving_error(Writer(), downstream, completed_downstream=downstream)
    assert downstream.closed


async def test_first_close_timeout_still_closes_second_writer():
    class HungWriter(Writer):
        async def wait_closed(self):
            await asyncio.Event().wait()

    first, second = HungWriter(), Writer()
    with pytest.raises(TimeoutError):
        await close_writers_preserving_error(first, second)
    assert first.closed and second.closed


async def test_close_cancels_and_awaits_pending_connection():
    owner = ProxyTasks()
    started = asyncio.Event()
    finished = asyncio.Event()

    async def forward(_reader, _writer):
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            finished.set()

    owner.start(None, Writer(), forward)
    await started.wait()
    await owner.close()
    assert finished.is_set()
    assert not owner.tasks


async def test_failed_pump_cancels_and_awaits_sibling():
    started, finished = asyncio.Event(), asyncio.Event()

    async def failing():
        await started.wait()
        raise ConnectionResetError("synthetic")

    async def sibling():
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            finished.set()

    with pytest.raises(ExceptionGroup) as failure:
        await pump_both(failing(), sibling())
    assert isinstance(failure.value.exceptions[0], ConnectionResetError)
    assert finished.is_set()


@pytest.mark.parametrize("order", ["external_before", "external_after", "swallowed_before"])
async def test_pump_preserves_external_cancellation(monkeypatch, order):
    sibling_task = asyncio.get_running_loop().create_future()
    started, finalizing, release, fail_now, second_wait = (asyncio.Event() for _ in range(5))
    original_wait = asyncio.wait
    pump_task = None
    calls = 0

    async def observed_wait(*args, **kwargs):
        nonlocal calls
        if asyncio.current_task() is pump_task:
            calls += 1
            if calls == 2:
                second_wait.set()
        return await original_wait(*args, **kwargs)

    monkeypatch.setattr(asyncio, "wait", observed_wait)

    async def sibling():
        sibling_task.set_result(asyncio.current_task())
        started.set()
        try:
            if order == "swallowed_before":
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    finalizing.set()
                await asyncio.Event().wait()
            else:
                await asyncio.Event().wait()
        finally:
            finalizing.set()
            await release.wait()

    async def failing():
        await fail_now.wait()
        raise ValueError("synthetic failure")

    pump_task = asyncio.create_task(pump_both(sibling(), failing()))
    target = await sibling_task
    await started.wait()
    try:
        if order != "external_after":
            target.cancel()
            await asyncio.wait_for(finalizing.wait(), 2)
        fail_now.set()
        await asyncio.wait_for(second_wait.wait(), 2)
        if order == "external_after":
            await asyncio.wait_for(finalizing.wait(), 2)
            target.cancel()
        release.set()
        with pytest.raises(BaseExceptionGroup) as failure:
            await asyncio.wait_for(pump_task, 2)
        assert any(isinstance(error, ValueError) for error in failure.value.exceptions)
        assert any(isinstance(error, asyncio.CancelledError) for error in failure.value.exceptions)
        assert target.cancelling() == 2
    finally:
        release.set()
        if not pump_task.done():
            pump_task.cancel()
        await asyncio.gather(pump_task, return_exceptions=True)
        if not target.done():
            target.cancel()
        await asyncio.gather(target, return_exceptions=True)


async def test_resistant_pump_exposes_pending_for_eventual_cleanup():
    started, release = asyncio.Event(), asyncio.Event()

    async def failing():
        await started.wait()
        raise ConnectionResetError("synthetic")

    async def resistant():
        started.set()
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue

    with pytest.raises(ExceptionGroup) as failure:
        await pump_both(failing(), resistant())
    timeout = next(
        error for error in failure.value.exceptions if isinstance(error, PumpDrainTimeout)
    )
    assert len(timeout.pending) == 1
    release.set()
    await asyncio.gather(*timeout.pending)
    assert all(task.done() for task in timeout.pending)


async def test_caller_cancellation_preserves_sibling_cleanup_error():
    started = asyncio.Event()

    async def failing_cleanup():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            raise ValueError("synthetic sibling cleanup")

    async def other():
        await asyncio.Event().wait()

    task = asyncio.create_task(pump_both(failing_cleanup(), other()))
    await started.wait()
    task.cancel()
    with pytest.raises(BaseExceptionGroup) as failure:
        await task
    assert any(isinstance(error, asyncio.CancelledError) for error in failure.value.exceptions)
    assert any(isinstance(error, ValueError) for error in failure.value.exceptions)


async def test_existing_external_cancellation_is_surfaced():
    owner = ProxyTasks()
    started = asyncio.Event()

    async def forward(_reader, _writer):
        started.set()
        await asyncio.Event().wait()

    owner.start(None, Writer(), forward)
    await started.wait()
    task = next(iter(owner.tasks))
    task.cancel()
    with pytest.raises(BaseExceptionGroup) as failure:
        await owner.close()
    assert isinstance(failure.value.exceptions[0], asyncio.CancelledError)
    assert not owner.tasks


async def test_external_cancellation_after_close_cancel_is_surfaced():
    owner = ProxyTasks()
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def forward(_reader, _writer):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            await asyncio.Event().wait()

    owner.start(None, Writer(), forward)
    await started.wait()
    task = next(iter(owner.tasks))
    closing = asyncio.create_task(owner.close())
    await cancelled.wait()
    task.cancel()
    with pytest.raises(BaseExceptionGroup) as failure:
        await closing
    assert any(isinstance(error, asyncio.CancelledError) for error in failure.value.exceptions)
    assert not owner.tasks


@pytest.mark.parametrize("late_error", [False, True])
async def test_harness_drains_accepted_request_before_cancel(tmp_path, late_error):
    from tests.integration.whatsapp_signed_harness import SignedMtlsHarness

    started, drain_started, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    listener_closed = asyncio.Event()
    listener_waited = asyncio.Event()
    cancelled = False
    error = ssl.SSLError("synthetic late upstream failure")

    class ObservedProxyTasks(ProxyTasks):
        async def drain(self):
            drain_started.set()
            await super().drain()

    async def forward(_reader, _writer):
        nonlocal cancelled
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled = True
            raise
        if late_error:
            raise error

    owner = ObservedProxyTasks()

    class Listener:
        def close(self):
            listener_closed.set()

        async def wait_closed(self):
            assert listener_closed.is_set()
            assert not owner.tasks
            listener_waited.set()

    directory = tmp_path / "synthetic-harness"
    directory.mkdir()
    harness = SimpleNamespace(
        backend_proxy=Listener(),
        proxy=None,
        one_shots=[],
        connections=owner,
        server=None,
        task=None,
        directory=directory,
    )
    owner.start(None, Writer(), forward)
    await started.wait()
    closing = asyncio.create_task(SignedMtlsHarness.close(harness))
    try:
        await asyncio.wait_for(drain_started.wait(), 2)
        assert listener_closed.is_set() and not listener_waited.is_set()
        assert not closing.done() and not cancelled
        release.set()
        if late_error:
            with pytest.raises(BaseExceptionGroup) as failure:
                await asyncio.wait_for(closing, 2)
            nested = failure.value.exceptions[0]
            assert isinstance(nested, BaseExceptionGroup)
            assert error in nested.exceptions
        else:
            await asyncio.wait_for(closing, 2)
        assert not cancelled and not owner.tasks and listener_waited.is_set()
    finally:
        release.set()
        if not closing.done():
            closing.cancel()
        await asyncio.gather(closing, return_exceptions=True)


async def test_harness_drain_timeout_is_reported_and_remaining_task_cancelled(tmp_path):
    from tests.integration.whatsapp_signed_harness import SignedMtlsHarness

    started = asyncio.Event()
    cancelled = asyncio.Event()

    class TimedOutProxyTasks(ProxyTasks):
        async def drain(self):
            raise TimeoutError("synthetic drain timeout")

    async def forward(_reader, _writer):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    owner = TimedOutProxyTasks()
    directory = tmp_path / "synthetic-harness"
    directory.mkdir()
    harness = SimpleNamespace(
        backend_proxy=None,
        proxy=None,
        one_shots=[],
        connections=owner,
        server=None,
        task=None,
        directory=directory,
    )
    owner.start(None, Writer(), forward)
    await started.wait()
    with pytest.raises(BaseExceptionGroup) as failure:
        await SignedMtlsHarness.close(harness)
    assert any(isinstance(item, TimeoutError) for item in failure.value.exceptions)
    assert cancelled.is_set() and not owner.tasks


async def test_harness_actual_drain_timeout_stays_within_outer_bound(tmp_path):
    from tests.integration.whatsapp_signed_harness import SignedMtlsHarness

    owner = ProxyTasks()
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def forward(_reader, _writer):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    directory = tmp_path / "synthetic-harness"
    directory.mkdir()
    harness = SimpleNamespace(
        backend_proxy=None,
        proxy=None,
        one_shots=[],
        connections=owner,
        server=None,
        task=None,
        directory=directory,
    )
    owner.start(None, Writer(), forward)
    await started.wait()
    start = asyncio.get_running_loop().time()
    with pytest.raises(BaseExceptionGroup) as failure:
        await asyncio.wait_for(SignedMtlsHarness.close(harness), 15)
    elapsed = asyncio.get_running_loop().time() - start
    assert 4.5 <= elapsed < 15
    nested = failure.value.exceptions[0]
    assert isinstance(nested, BaseExceptionGroup)
    assert any(isinstance(item, TimeoutError) for item in nested.exceptions)
    assert cancelled.is_set() and not owner.tasks


async def test_harness_external_cancellation_during_drain_is_reported(tmp_path):
    from tests.integration.whatsapp_signed_harness import SignedMtlsHarness

    entered, started, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class ObservedProxyTasks(ProxyTasks):
        async def drain(self):
            entered.set()
            await super().drain()

    async def forward(_reader, _writer):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    owner = ObservedProxyTasks()
    directory = tmp_path / "synthetic-harness"
    directory.mkdir()
    harness = SimpleNamespace(
        backend_proxy=None,
        proxy=None,
        one_shots=[],
        connections=owner,
        server=None,
        task=None,
        directory=directory,
    )
    owner.start(None, Writer(), forward)
    await started.wait()
    closing = asyncio.create_task(SignedMtlsHarness.close(harness))
    await asyncio.wait_for(entered.wait(), 2)
    closing.cancel()
    with pytest.raises(BaseExceptionGroup) as failure:
        await asyncio.wait_for(closing, 2)
    assert any(isinstance(item, asyncio.CancelledError) for item in failure.value.exceptions)
    assert cancelled.is_set() and not owner.tasks


async def test_caller_cancellation_preserves_pending_task_ownership():
    owner = ProxyTasks()
    started, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def forward(_reader, _writer):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            await release.wait()

    owner.start(None, Writer(), forward)
    await started.wait()
    close_task = asyncio.create_task(owner.close())
    await cancelled.wait()
    close_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await close_task
    assert len(owner.tasks) == 1
    release.set()
    await asyncio.gather(*owner.tasks)
    await owner.close()
    assert not owner.tasks


async def test_drain_timeout_retains_task_until_eventual_cleanup():
    owner = ProxyTasks()
    started, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def forward(_reader, _writer):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            await release.wait()

    owner.start(None, Writer(), forward)
    await started.wait()
    with pytest.raises(ExceptionGroup) as failure:
        await owner.close()
    assert cancelled.is_set()
    assert any(isinstance(error, TimeoutError) for error in failure.value.exceptions)
    assert len(owner.tasks) == 1
    release.set()
    await asyncio.gather(*owner.tasks)
    await owner.close()
    assert not owner.tasks
