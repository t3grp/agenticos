"""Own synthetic proxy callbacks and preserve their cleanup errors."""

import asyncio
import errno
import re
import sys
from dataclasses import dataclass


class PumpDrainTimeout(TimeoutError):
    def __init__(self, pending):
        super().__init__("synthetic pump drain timed out")
        self.pending = pending


@dataclass(frozen=True)
class ResponseObservation:
    framing: str
    framed_read: bool
    drained: bool
    complete: bool

    def __post_init__(self):
        if self.framing not in {"content-length", "chunked", "bodyless", "unframed", "ambiguous"}:
            raise ValueError("unsupported synthetic response framing")


def framing_kind(head):
    lines = head.split(b"\r\n")
    status = lines[0].split(b" ", 2)
    if len(status) < 2 or not status[1].isdigit():
        return "ambiguous"
    lengths = [
        line.split(b":", 1)[1].strip()
        for line in lines[1:]
        if line.lower().startswith(b"content-length:")
    ]
    encodings = [
        line.split(b":", 1)[1].strip().lower()
        for line in lines[1:]
        if line.lower().startswith(b"transfer-encoding:")
    ]
    if len(lengths) > 1 or len(encodings) > 1 or (lengths and encodings):
        return "ambiguous"
    if encodings:
        return "chunked" if encodings == [b"chunked"] else "ambiguous"
    if lengths:
        return "content-length" if lengths[0].isdigit() else "ambiguous"
    code = int(status[1])
    return "bodyless" if 100 <= code < 200 or code in {204, 304} else "unframed"


def _raise_pump_failures(errors):
    raise BaseExceptionGroup("synthetic pump failures", errors)


async def read_http_message(reader, *, response=False):
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
    if len(head) > 16384:
        raise ValueError("synthetic HTTP headers exceed limit")
    if response and framing_kind(head) in {"ambiguous", "unframed"}:
        raise ValueError("synthetic HTTP response framing is ambiguous")
    lines = head.split(b"\r\n")
    lengths = [line for line in lines if line.lower().startswith(b"content-length:")]
    encodings = [line for line in lines if line.lower().startswith(b"transfer-encoding:")]
    if len(lengths) > 1 or len(encodings) > 1 or (lengths and encodings):
        raise ValueError("synthetic HTTP framing is ambiguous")
    length = next(
        (
            int(line.split(b":", 1)[1])
            for line in lines
            if line.lower().startswith(b"content-length:")
        ),
        0,
    )
    if length > 8 * 1024 * 1024:
        raise ValueError("synthetic HTTP body exceeds limit")
    if encodings and encodings[0].split(b":", 1)[1].strip().lower() != b"chunked":
        raise ValueError("unsupported synthetic transfer encoding")
    if encodings:
        chunks = bytearray()
        while True:
            line = await asyncio.wait_for(reader.readuntil(b"\r\n"), 10)
            if len(line) > 8192:
                raise ValueError("synthetic chunk line exceeds limit")
            size_text = line[:-2].split(b";", 1)[0]
            if not re.fullmatch(rb"[0-9A-Fa-f]+", size_text):
                raise ValueError("invalid synthetic chunk size")
            size = int(size_text, 16)
            chunks.extend(line)
            if size == 0:
                trailer_bytes = 0
                while True:
                    trailer = await asyncio.wait_for(reader.readuntil(b"\r\n"), 10)
                    trailer_bytes += len(trailer)
                    if trailer_bytes > 16384:
                        raise ValueError("synthetic trailers exceed limit")
                    chunks.extend(trailer)
                    if trailer == b"\r\n":
                        break
                    name, separator, _ = trailer[:-2].partition(b":")
                    if not separator or not re.fullmatch(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name):
                        raise ValueError("invalid synthetic trailer")
                break
            if len(chunks) + size + 2 > 8 * 1024 * 1024:
                raise ValueError("synthetic chunked body exceeds limit")
            data = await asyncio.wait_for(reader.readexactly(size + 2), 10)
            if not data.endswith(b"\r\n"):
                raise ValueError("invalid synthetic chunk terminator")
            chunks.extend(data)
        return head, bytes(chunks)
    return head, await asyncio.wait_for(reader.readexactly(length), 10)


def response_has_explicit_boundary(head):
    lines = head.split(b"\r\n")
    status = lines[0].split(b" ", 2)
    if len(status) < 2 or not status[1].isdigit():
        return False
    code = int(status[1])
    lengths = [
        line.split(b":", 1)[1].strip()
        for line in lines[1:]
        if line.lower().startswith(b"content-length:")
    ]
    encodings = [
        line.split(b":", 1)[1].strip().lower()
        for line in lines[1:]
        if line.lower().startswith(b"transfer-encoding:")
    ]
    if len(lengths) > 1 or len(encodings) > 1 or (lengths and encodings):
        return False
    if encodings:
        return encodings == [b"chunked"]
    if lengths:
        return lengths[0].isdigit()
    return 100 <= code < 200 or code in {204, 304}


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
    state["expected_error"] = (identity, stage, error)


async def close_one_shot_writer(state, writer):
    identity = state.get("identity")
    eligible = (
        identity is not None
        and identity.operation == "first-send-drop"
        and state["outcome"] == "response-omitted"
        and not state.get("downstream_reset")
    )
    suppressed = await close_writers_preserving_error(
        writer, completed_downstream=writer if eligible else None
    )
    if suppressed:
        state["downstream_reset"] = (identity, "wait_closed", suppressed)


class RouteFirstSend:
    def __init__(self, original_post, drop_origin):
        self.original_post = original_post
        self.drop_origin = drop_origin
        self.redirects = 0

    async def __call__(
        self, client_instance, client, target, account_id, generation, boot, operation, body
    ):
        if operation == "send" and self.redirects == 0:
            self.redirects += 1
            target = self.drop_origin
        return await self.original_post(
            client_instance, client, target, account_id, generation, boot, operation, body
        )


async def pump_both(first, second):
    """Own both pumps and report cancellation-resistant pending tasks."""
    tasks = {asyncio.create_task(first), asyncio.create_task(second)}
    errors = []
    observed = set()
    owned_cancellations = {}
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
                if task.cancel():
                    owned_cancellations[task] = owned_cancellations.get(task, 0) + 1
        done, pending = await asyncio.wait(pending, timeout=5) if pending else (set(), set())
        for task in done:
            observed.add(task)
            try:
                task.result()
            except asyncio.CancelledError as error:
                if task.cancelling() > owned_cancellations.get(task, 0):
                    errors.append(error)
            except BaseException as error:
                errors.append(error)
        if pending:
            errors.append(PumpDrainTimeout(pending))
        if errors:
            _raise_pump_failures(errors)
    except BaseException as original:
        for task in tasks:
            if not task.done() and task.cancel():
                owned_cancellations[task] = owned_cancellations.get(task, 0) + 1
        remaining = {task for task in tasks if not task.done()}
        if remaining:
            _, remaining = await asyncio.wait(remaining, timeout=5)
        cleanup_errors = []
        for task in tasks - observed - remaining:
            try:
                task.result()
            except asyncio.CancelledError as error:
                if task.cancelling() > owned_cancellations.get(task, 0):
                    cleanup_errors.append(error)
            except BaseException as error:
                cleanup_errors.append(error)
        if remaining:
            cleanup_errors.append(PumpDrainTimeout(remaining))
        if cleanup_errors:
            raise BaseExceptionGroup(
                "synthetic pump cancellation failed", [original, *cleanup_errors]
            ) from None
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
        owned_cancellations = {}
        for task in tasks:
            if not task.done() and task.cancel():
                owned_cancellations[task] = owned_cancellations.get(task, 0) + 1
        done, pending = await asyncio.wait(tasks, timeout=5) if tasks else (set(), set())
        self.tasks.difference_update(done)
        failures = []
        for task in done:
            try:
                task.result()
            except asyncio.CancelledError as error:
                if task.cancelling() > owned_cancellations.get(task, 0):
                    failures.append(error)
            except BaseException as error:
                failures.append(error)
        if pending:
            failures.append(TimeoutError("synthetic proxy task drain timed out"))
        if failures:
            raise BaseExceptionGroup("synthetic proxy failures", failures)


async def close_writers_preserving_error(
    *writers,
    completed_downstream=None,
    diagnostic_roles=(),
    response_complete=None,
    observation=None,
):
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
            failures.append((writer, "close", error))
    for writer in active:
        try:
            async with asyncio.timeout(2):
                await writer.wait_closed()
        except BaseException as error:
            failures.append((writer, "wait_closed", error))
    if failures:
        if (
            original is None
            and len(failures) == 1
            and failures[0][0] is completed_downstream
            and failures[0][1] == "wait_closed"
            and isinstance(failures[0][2], ConnectionResetError)
        ):
            return failures[0][2]
        for writer, _stage, error in failures:
            role = next(
                (name for candidate, name in diagnostic_roles if candidate is writer), "unlabelled"
            )
            error.add_note(f"synthetic writer_role={role} response_complete={response_complete}")
            if observation is not None:
                error.add_note(
                    f"synthetic framing={observation.framing} framed_read={observation.framed_read} "
                    f"drained={observation.drained}"
                )
        errors = ([original] if original is not None else []) + [error for _, _, error in failures]
        if len(errors) == 1:
            raise errors[0]
        raise BaseExceptionGroup("forward and close failed", errors) from None
    return None
