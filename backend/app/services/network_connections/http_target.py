"""Probe and request one pinned HTTP/HTTPS/MCP network target (#485 slice 4).

The destination is never the caller's: `authorize_target_use` re-admits the
target before the broker child opens, on every lease renewal and before every
request, and the child is started with the target's peer, scheme, port and
path prefix fixed for its life. A request names only a method, a path inside
that prefix, headers and a bounded body; the broker dials the address the
live netmap gives the pinned peer and follows no redirect.

Every attempt is audited as `network_target.probe` / `network_target.request`
with the actor, organization, connection, target, operation and result -
never the path, headers or body, which may carry a caller's credential.
Refusals are one generic sentence, so probing cannot tell a missing target
from one shared with somebody else.
"""

import asyncio
import base64
import binascii
import json
import re
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import unquote
from uuid import UUID, uuid4

from pydantic import ValidationError

from app.core.audit import record_audit
from app.core.config import settings
from app.core.exceptions import AppException, AuthorizationError, BadRequestError
from app.core.permissions import AuthContext
from app.core.vault import seal, unseal
from app.db.session import get_worker_db_context
from app.repositories import network_connection_repo
from app.services.access import NETWORK_TARGET
from app.services.network_connections.authority import (
    AuthorizedNetworkTarget,
    authorize_target_use,
)
from app.services.network_connections.broker import BrokerFailure, TailscaleBroker
from app.services.network_connections.protocol import (
    HEARTBEAT_SECONDS,
    HTTP_FRAME_ADAPTER,
    LEASE_SECONDS,
    MAX_FRAME_BYTES,
    CompleteFrame,
    DataFrame,
    DoneFrame,
    ErrorFrame,
    FailedFrame,
    HttpReadyFrame,
    HttpResponseFrame,
    NodeState,
    StateFrame,
    StatusFrame,
)
from app.services.network_connections.secrets import connection_scope, write_key_version

CONNECT_SECONDS = 75
REQUEST_SECONDS = 75
MAX_REQUEST_BODY_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024
PROBE_MAX_BYTES = 64 * 1024
MAX_PATH_BYTES = 4096
MAX_HEADERS = 32
MAX_HEADER_VALUE_BYTES = 4096

HTTP_SERVICE_TYPES = frozenset({"http", "https", "mcp"})
_UNAVAILABLE = "This network target is not available"
_HEADER_NAME = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_REFUSED_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "connection",
        "keep-alive",
        "proxy-connection",
        "proxy-authorization",
        "proxy-authenticate",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "expect",
    }
)


class NetworkTargetUnavailable(BadRequestError):
    """The target cannot be reached now; the message is safe to show anyone."""

    message = _UNAVAILABLE


class NetworkTargetRequestFailed(BadRequestError):
    """One request failed at the far side; `code` is the broker's fixed code."""

    def __init__(self, code: str) -> None:
        super().__init__(message=_UNAVAILABLE, details={"code": code})
        # After super: the domain base stamps its own `code` on the instance.
        self.code = code


@dataclass(frozen=True)
class HttpTargetResponse:
    status: int
    headers: dict[str, list[str]]
    body: bytes = field(repr=False)
    truncated: bool = False


@dataclass(frozen=True)
class ProbeResult:
    reachable: bool
    status: int | None = None
    truncated: bool = False


def scheme_for(service_type: str, port: int) -> str:
    """The wire scheme a target's service type pins.

    An MCP target is streamable HTTP: HTTPS on the TLS port, HTTP elsewhere -
    the port the administrator registered is the only signal there is.
    """
    if service_type == "https" or (service_type == "mcp" and port == 443):
        return "https"
    return "http"


def path_problem(path: str, path_prefix: str | None) -> str | None:
    """Why `path` may not be requested under `path_prefix`, or `None`.

    Mirrors the broker's confinement, so a refusal is a typed error here
    rather than a dead child there; the broker checks again regardless.
    """
    if (
        not path
        or len(path.encode()) > MAX_PATH_BYTES
        or not path.startswith("/")
        or path.startswith("//")
        or "://" in path
        or "\\" in path
        or "#" in path
        or any(ord(char) < 0x21 or ord(char) == 0x7F for char in path)
    ):
        return "The path must stay inside this target"
    raw_path = path.split("?", 1)[0]
    decoded = unquote(raw_path)
    if "\\" in decoded or any(segment in (".", "..") for segment in decoded.split("/")[1:]):
        return "The path must stay inside this target"
    prefix = (path_prefix or "/").rstrip("/") or "/"
    if prefix != "/" and raw_path != prefix and not raw_path.startswith(prefix + "/"):
        return "The path must stay inside this target"
    return None


def headers_problem(headers: dict[str, str]) -> str | None:
    """Why these caller headers may not be sent, or `None`.

    Caller headers pass through - `Authorization` included, since the
    target's own service may need it - except hop-by-hop headers, `Host`
    and `Content-Length`, which name a destination and framing the broker
    owns.
    """
    if len(headers) > MAX_HEADERS:
        return "Too many headers"
    for name, value in headers.items():
        if (
            not _HEADER_NAME.match(name)
            or name.lower() in _REFUSED_HEADERS
            or len(value.encode()) > MAX_HEADER_VALUE_BYTES
            or any((ord(char) < 0x20 and char != "\t") or ord(char) == 0x7F for char in value)
        ):
            return "A header cannot be sent to this target"
    return None


@dataclass(frozen=True)
class _Pinned:
    """The target shape this client opened with; a change mid-session refuses."""

    connection_id: UUID
    peer_id: str
    scheme: str
    port: int
    path_prefix: str | None
    service_type: str


@dataclass
class _Pending:
    id: int
    done: asyncio.Future[bool]
    max_bytes: int
    status: int | None = None
    headers: dict[str, list[str]] = field(default_factory=dict)
    body: bytearray = field(default_factory=bytearray)


class NetworkTargetClient(TailscaleBroker):
    """One child, one lease, one pinned HTTP target, one request at a time.

    The lease and heartbeat shape is `SmbShare`'s; authority is stronger -
    the run's principal is re-admitted against the target and its connection
    before opening, on every renewal and before every request, and the
    pinned shape must not have changed underneath the session.
    """

    def __init__(self, *, ctx: AuthContext, target_id: UUID, action: Literal["probe", "request"]):
        super().__init__(settings.TAILSCALE_BROKER_PATH)
        self.ctx = ctx
        self.target_id = target_id
        self.action = action
        self.lease_id = uuid4()
        self.pinned: _Pinned | None = None
        self._generation: int | None = None
        self._node_id: str | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._pump: asyncio.Task[None] | None = None
        self._ready: asyncio.Future[None] | None = None
        self._pending: _Pending | None = None
        self._failure: NetworkTargetUnavailable | None = None
        self._lock = asyncio.Lock()
        self._next_id = 0
        self._sequence = 0

    @property
    def connection_id(self) -> UUID | None:
        return self.pinned.connection_id if self.pinned is not None else None

    async def _authorize(self) -> AuthorizedNetworkTarget:
        async with get_worker_db_context() as db:
            admitted = await authorize_target_use(db, self.ctx, self.target_id, self.action)
        target = admitted.target
        if target.service_type not in HTTP_SERVICE_TYPES:
            raise AuthorizationError(message=_UNAVAILABLE)
        pinned = _Pinned(
            connection_id=admitted.connection.id,
            peer_id=target.peer_id,
            scheme=scheme_for(target.service_type, target.port),
            port=target.port,
            path_prefix=target.path_prefix,
            service_type=target.service_type,
        )
        if self.pinned is None:
            self.pinned = pinned
        elif pinned != self.pinned:
            raise AuthorizationError(message=_UNAVAILABLE)
        return admitted

    async def open(self) -> None:
        if not settings.TAILSCALE_ENABLED or not self.available():
            raise NetworkTargetUnavailable()
        await self._authorize()
        state = await self._claim()
        pinned = self.pinned
        assert pinned is not None
        try:
            self._process = await self.spawn()
            await self._bounded(self._renew)
            await self._send(
                {
                    "version": 1,
                    "type": "start",
                    "connection_id": str(pinned.connection_id),
                    "hostname": f"t3os-{pinned.connection_id.hex[:20]}",
                    "mode": "http",
                    "state": state.wire_state(),
                    "http": {
                        "peer_id": pinned.peer_id,
                        "scheme": pinned.scheme,
                        "port": pinned.port,
                        "path_prefix": pinned.path_prefix or "",
                    },
                }
            )
            self._ready = asyncio.get_running_loop().create_future()
            self._pump = asyncio.create_task(self._consume(self._process))
            async with asyncio.timeout(CONNECT_SECONDS):
                await self._ready
        except BrokerFailure, TimeoutError:
            await self.close()
            raise NetworkTargetUnavailable() from None
        except BaseException:
            await self.close()
            raise

    async def request(
        self,
        *,
        method: Literal["GET", "POST"],
        path: str,
        headers: dict[str, str] | None = None,
        body: bytes = b"",
        max_bytes: int = MAX_RESPONSE_BYTES,
    ) -> HttpTargetResponse:
        """One bounded request inside the pinned prefix, or a generic refusal."""
        pinned = self.pinned
        if pinned is None:
            raise NetworkTargetUnavailable()
        problem = path_problem(path, pinned.path_prefix) or headers_problem(headers or {})
        if (
            problem is not None
            or len(body) > MAX_REQUEST_BODY_BYTES
            or not (1 <= max_bytes <= MAX_RESPONSE_BYTES)
        ):
            raise BadRequestError(message=problem or "The request exceeds this target's limits")
        if pinned.service_type == "mcp" and method != "POST":
            raise BadRequestError(message="An MCP target takes POST requests")
        async with self._lock:
            if self._failure is not None:
                raise self._failure
            await self._bounded(self._renew)
            self._next_id += 1
            pending = _Pending(
                id=self._next_id,
                done=asyncio.get_running_loop().create_future(),
                max_bytes=max_bytes,
            )
            self._pending = pending
            try:
                await self._send(
                    {
                        "type": "http_request",
                        "id": pending.id,
                        "method": method,
                        "path": path,
                        "headers": headers or {},
                        "body_b64": base64.b64encode(body).decode(),
                        "max_bytes": max_bytes,
                    }
                )
                async with asyncio.timeout(REQUEST_SECONDS):
                    truncated = await asyncio.shield(pending.done)
            except BrokerFailure, TimeoutError:
                self._failure = NetworkTargetUnavailable()
                raise self._failure from None
            finally:
                self._pending = None
            if pending.status is None:
                raise NetworkTargetUnavailable()
            return HttpTargetResponse(
                status=pending.status,
                headers=pending.headers,
                body=bytes(pending.body),
                truncated=truncated,
            )

    async def close(self) -> None:
        if self._pump is not None:
            self._pump.cancel()
            with suppress(asyncio.CancelledError):
                await self._pump
            self._pump = None
        if self._ready is not None and self._ready.done() and not self._ready.cancelled():
            self._ready.exception()
        if self._process is not None:
            await self._stop(self._process)
            self._process = None
        if self._generation is not None and self.pinned is not None:
            async with get_worker_db_context() as db:
                await network_connection_repo.release_lease(
                    db,
                    organization_id=self.ctx.organization_id,
                    connection_id=self.pinned.connection_id,
                    lease_id=self.lease_id,
                    expected_policy_generation=self._generation,
                )
            self._generation = None

    async def _claim(self) -> NodeState:
        pinned = self.pinned
        assert pinned is not None
        async with get_worker_db_context() as db:
            row = await network_connection_repo.get_by_id(
                db,
                organization_id=self.ctx.organization_id,
                connection_id=pinned.connection_id,
                for_update=True,
            )
            if row is None or row.state_payload is None:
                raise NetworkTargetUnavailable()
            if row.runtime_state != "stopped" or (
                await network_connection_repo.claim_lease(
                    db,
                    organization_id=self.ctx.organization_id,
                    connection_id=pinned.connection_id,
                    lease_id=self.lease_id,
                    expected_policy_generation=row.policy_generation,
                    desired_state="active",
                    lease_seconds=LEASE_SECONDS,
                )
                is None
            ):
                raise NetworkTargetUnavailable()
            state = NodeState.model_validate_json(
                unseal(
                    row.state_payload,
                    scope=connection_scope(row),
                    key_version=row.secret_key_version,
                )
            )
            generation = row.policy_generation
            self._node_id = row.node_id
        self._generation = generation
        return state

    async def _renew(self) -> None:
        """Re-admit the principal and renew the lease, or lose the session."""
        if not settings.TAILSCALE_ENABLED:
            raise NetworkTargetUnavailable()
        await self._authorize()
        pinned = self.pinned
        assert pinned is not None
        async with get_worker_db_context() as db:
            if self._generation is None or not await network_connection_repo.renew_lease(
                db,
                organization_id=self.ctx.organization_id,
                connection_id=pinned.connection_id,
                lease_id=self.lease_id,
                expected_policy_generation=self._generation,
                desired_state="active",
                lease_seconds=LEASE_SECONDS,
            ):
                raise NetworkTargetUnavailable()

    async def _persist(self, frame: StateFrame) -> None:
        pinned = self.pinned
        assert pinned is not None
        async with get_worker_db_context() as db:
            row = await network_connection_repo.get_by_id(
                db,
                organization_id=self.ctx.organization_id,
                connection_id=pinned.connection_id,
                for_update=True,
            )
            if row is None or self._generation is None:
                raise BrokerFailure("lease_lost")
            sealed = seal(
                json.dumps(
                    {
                        "state": {
                            key: value.get_secret_value() for key, value in frame.state.items()
                        }
                    },
                    separators=(",", ":"),
                ),
                scope=connection_scope(row),
                key_version=write_key_version(row),
            )
            updated = await network_connection_repo.update(
                db,
                organization_id=self.ctx.organization_id,
                connection_id=pinned.connection_id,
                changes={
                    "state_payload": sealed.ciphertext,
                    "secret_key_version": sealed.key_version,
                    "state_sequence": row.state_sequence + 1,
                },
                lease_id=self.lease_id,
                expected_policy_generation=self._generation,
            )
            if updated is None:
                raise BrokerFailure("lease_lost")

    async def _send(self, frame: dict[str, object]) -> None:
        if self._process is None or self._process.stdin is None:
            raise BrokerFailure("runtime_unavailable")
        await self._write(self._process.stdin, json.dumps(frame, separators=(",", ":")))

    async def _consume(self, process: asyncio.subprocess.Process) -> None:
        try:
            await self._receive_http(process)
        except NetworkTargetUnavailable as exc:
            self._fail(exc)
        except Exception:
            # Frame contents can carry node state; neither is kept.
            self._fail(NetworkTargetUnavailable())

    def _fail(self, failure: NetworkTargetUnavailable) -> None:
        self._failure = failure
        if self._ready is not None and not self._ready.done():
            self._ready.set_exception(failure)
        if self._pending is not None and not self._pending.done.done():
            self._pending.done.set_exception(failure)

    async def _receive_http(self, process: asyncio.subprocess.Process) -> None:
        if process.stdout is None:
            raise BrokerFailure("runtime_unavailable")
        loop = asyncio.get_running_loop()
        next_heartbeat = 0.0
        while True:
            if loop.time() >= next_heartbeat:
                await self._bounded(self._renew)
                await self._send({"type": "heartbeat"})
                next_heartbeat = loop.time() + HEARTBEAT_SECONDS
            try:
                raw = await asyncio.wait_for(process.stdout.readline(), timeout=1)
            except TimeoutError:
                continue
            if not raw or len(raw) > MAX_FRAME_BYTES:
                raise BrokerFailure("runtime_disconnected")
            try:
                frame = HTTP_FRAME_ADAPTER.validate_json(raw)
            except ValidationError:
                raise BrokerFailure("invalid_runtime_response") from None
            if isinstance(frame, StateFrame):
                if frame.sequence != self._sequence + 1:
                    raise BrokerFailure("invalid_runtime_sequence")
                await self._bounded(lambda state=frame: self._persist(state))
                self._sequence = frame.sequence
                await self._send({"type": "ack", "sequence": self._sequence})
            elif isinstance(frame, StatusFrame):
                if frame.key_expired or frame.backend_state in ("NeedsLogin", "NeedsMachineAuth"):
                    raise NetworkTargetUnavailable()
                if frame.node_id and self._node_id and frame.node_id != self._node_id:
                    raise NetworkTargetUnavailable()
            elif isinstance(frame, ErrorFrame | CompleteFrame):
                raise NetworkTargetUnavailable()
            elif isinstance(frame, HttpReadyFrame):
                if self._ready is None or self._ready.done():
                    raise BrokerFailure("invalid_runtime_sequence")
                self._ready.set_result(None)
            else:
                self._answer(frame)

    def _answer(self, frame: HttpResponseFrame | DataFrame | DoneFrame | FailedFrame) -> None:
        pending = self._pending
        if pending is None or pending.id != frame.id or pending.done.done():
            raise BrokerFailure("invalid_runtime_sequence")
        if isinstance(frame, HttpResponseFrame):
            if pending.status is not None:
                raise BrokerFailure("invalid_runtime_sequence")
            pending.status = frame.status
            pending.headers = frame.headers
        elif isinstance(frame, DataFrame):
            try:
                chunk = base64.b64decode(frame.data, validate=True)
            except binascii.Error:
                raise BrokerFailure("invalid_runtime_response") from None
            if pending.status is None or len(pending.body) + len(chunk) > pending.max_bytes:
                raise BrokerFailure("invalid_runtime_response")
            pending.body.extend(chunk)
        elif isinstance(frame, FailedFrame):
            pending.done.set_exception(NetworkTargetRequestFailed(frame.code))
        else:
            pending.done.set_result(frame.truncated)


async def _audit(
    ctx: AuthContext,
    *,
    target_id: UUID,
    connection_id: UUID | None,
    operation: str,
    result: str,
    method: str | None = None,
    status: int | None = None,
) -> None:
    """One audit entry in its own transaction, so a refusal is recorded too."""
    details: dict[str, object] = {"operation": operation, "result": result}
    if connection_id is not None:
        details["connection_id"] = str(connection_id)
    if method is not None:
        details["method"] = method
    if status is not None:
        details["status"] = status
    async with get_worker_db_context() as db:
        await record_audit(
            db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action=f"network_target.{operation}",
            target_type=NETWORK_TARGET.key,
            target_id=str(target_id),
            details=details,
        )


async def probe_target(ctx: AuthContext, target_id: UUID) -> ProbeResult:
    """Is the pinned service answering? Any HTTP status is reachable."""
    client = NetworkTargetClient(ctx=ctx, target_id=target_id, action="probe")
    try:
        await client.open()
        pinned = client.pinned
        assert pinned is not None
        response = await client.request(
            method="GET",
            path=pinned.path_prefix or "/",
            max_bytes=PROBE_MAX_BYTES,
        )
    except NetworkTargetRequestFailed as exc:
        await _audit(
            ctx,
            target_id=target_id,
            connection_id=client.connection_id,
            operation="probe",
            result=exc.code,
            method="GET",
        )
        return ProbeResult(reachable=False)
    except AppException:
        await _audit(
            ctx,
            target_id=target_id,
            connection_id=client.connection_id,
            operation="probe",
            result="refused",
            method="GET",
        )
        raise
    finally:
        await client.close()
    await _audit(
        ctx,
        target_id=target_id,
        connection_id=client.connection_id,
        operation="probe",
        result="reachable",
        method="GET",
        status=response.status,
    )
    return ProbeResult(reachable=True, status=response.status, truncated=response.truncated)


async def request_target(
    ctx: AuthContext,
    target_id: UUID,
    *,
    method: Literal["GET", "POST"],
    path: str,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> HttpTargetResponse:
    """One request to a pinned target, audited without its contents."""
    client = NetworkTargetClient(ctx=ctx, target_id=target_id, action="request")
    try:
        await client.open()
        response = await client.request(
            method=method, path=path, headers=headers, body=body, max_bytes=max_bytes
        )
    except NetworkTargetRequestFailed as exc:
        await _audit(
            ctx,
            target_id=target_id,
            connection_id=client.connection_id,
            operation="request",
            result=exc.code,
            method=method,
        )
        raise NetworkTargetUnavailable() from None
    except AppException:
        await _audit(
            ctx,
            target_id=target_id,
            connection_id=client.connection_id,
            operation="request",
            result="refused",
            method=method,
        )
        raise
    finally:
        await client.close()
    await _audit(
        ctx,
        target_id=target_id,
        connection_id=client.connection_id,
        operation="request",
        result="answered",
        method=method,
        status=response.status,
    )
    return response
