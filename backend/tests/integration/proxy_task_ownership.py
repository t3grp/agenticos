"""Own synthetic proxy callbacks and preserve their cleanup errors."""

import asyncio
import errno
import sys


class PumpDrainTimeout(TimeoutError):
    def __init__(self, pending):
        super().__init__("synthetic pump drain timed out")
        self.pending = pending


def _raise_pump_failures(errors):
    raise BaseExceptionGroup("synthetic pump failures", errors)


def accept_boot_refusal(state, stage, error):
    identity = state.get("identity")
    if (
        identity is None
        or identity.operation != "boot-probe"
        or stage != "connect"
        or not isinstance(error, ConnectionRefusedError)
        or error.errno != errno.ECONNREFUSED
        or state["outcome"] is not None
    ):
        raise error
    state["outcome"] = "refused"


async def close_one_shot_writer(state, writer):
    try:
        await close_writers_preserving_error(writer)
    except ConnectionResetError:
        identity = state.get("identity")
        if (
            identity is None
            or identity.operation != "first-send-drop"
            or state["outcome"] != "response-omitted"
            or state.get("downstream_reset")
        ):
            raise
        state["downstream_reset"] = True


class RouteFirstSend:
    def __init__(self, original_post, drop_origin):
        self.original_post = original_post
        self.drop_origin = drop_origin
        self.redirects = 0

    async def __call__(self, client_instance, client, target, account_id, generation, boot, operation, body):
        if operation == "send" and self.redirects == 0:
            self.redirects += 1
            target = self.drop_origin
        return await self.original_post(client_instance, client, target, account_id, generation, boot, operation, body)


async def pump_both(first, second):
    """Own both pumps and report cancellation-resistant pending tasks."""
    tasks = {asyncio.create_task(first), asyncio.create_task(second)}
    errors = []
    observed = set()
    owned_cancellations = set()
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
        for task in done:
            observed.add(task)
            try:
                task.result()
            except BaseException as error:
                errors.append(error)
        if errors:
            for task in pending:
                owned_cancellations.add(task)
                task.cancel()
        done, pending = await asyncio.wait(pending, timeout=5) if pending else (set(), set())
        for task in done:
            observed.add(task)
            try:
                task.result()
            except asyncio.CancelledError:
                if not errors:
                    raise
            except BaseException as error:
                errors.append(error)
        if pending:
            errors.append(PumpDrainTimeout(pending))
        if errors:
            _raise_pump_failures(errors)
    except BaseException as original:
        for task in tasks:
            if not task.done():
                if not task.cancelling():
                    owned_cancellations.add(task)
                task.cancel()
        remaining = {task for task in tasks if not task.done()}
        if remaining:
            _, remaining = await asyncio.wait(remaining, timeout=5)
        cleanup_errors = []
        for task in tasks - observed - remaining:
            try:
                task.result()
            except asyncio.CancelledError as error:
                if task not in owned_cancellations:
                    cleanup_errors.append(error)
            except BaseException as error:
                cleanup_errors.append(error)
        if remaining:
            cleanup_errors.append(PumpDrainTimeout(remaining))
        if cleanup_errors:
            raise BaseExceptionGroup("synthetic pump cancellation failed", [original, *cleanup_errors]) from None
        raise


class ProxyTasks:
    def __init__(self):
        self.tasks: set[asyncio.Task] = set()

    def start(self, reader, writer, forward):
        self.tasks.add(asyncio.create_task(forward(reader, writer)))

    async def drain(self):
        tasks = tuple(self.tasks)
        done, pending = await asyncio.wait(tasks, timeout=5) if tasks else (set(), set())
        self.tasks.difference_update(done)
        failures = []
        for task in done:
            try:
                task.result()
            except BaseException as error:
                failures.append(error)
        if pending:
            failures.append(TimeoutError("synthetic proxy task drain timed out"))
        if failures:
            raise BaseExceptionGroup("synthetic proxy failures", failures)

    async def close(self):
        tasks = tuple(self.tasks)
        owned_cancellations = set()
        for task in tasks:
            if not task.done() and not task.cancelling():
                owned_cancellations.add(task)
                task.cancel()
        done, pending = await asyncio.wait(tasks, timeout=5) if tasks else (set(), set())
        self.tasks.difference_update(done)
        failures = []
        for task in done:
            try:
                task.result()
            except asyncio.CancelledError as error:
                if task not in owned_cancellations:
                    failures.append(error)
            except BaseException as error:
                failures.append(error)
        if pending:
            failures.append(TimeoutError("synthetic proxy task drain timed out"))
        if failures:
            raise BaseExceptionGroup("synthetic proxy failures", failures)


async def close_writers_preserving_error(*writers):
    """Close both sides without replacing an in-flight forwarding exception."""
    original = sys.exception()
    failures = []
    active = []
    for writer in writers:
        if writer is None:
            continue
        try:
            writer.close()
            active.append(writer)
        except BaseException as error:
            failures.append(error)
    for writer in active:
        try:
            async with asyncio.timeout(2):
                await writer.wait_closed()
        except BaseException as error:
            failures.append(error)
    if failures:
        errors = [original, *failures] if original is not None else failures
        if len(errors) == 1:
            raise errors[0]
        raise BaseExceptionGroup("forward and close failed", errors) from None
