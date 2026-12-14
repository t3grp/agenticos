"""Read one pinned file share through the organization's own node, for a scheduled sync.

A sync has no enrolling person or session, so it does not pass `authorize_node`.
Its authority is the stored binding: an organization connection that is still
active, signed in and still lists the selected device, rechecked with every lease
renewal. The session holds the connection's writer lease and never changes its
`runtime_state`, which belongs to the lifecycle jobs.
"""

import asyncio
import base64
import binascii
import builtins
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from pydantic import SecretStr, ValidationError

from app.core.config import settings
from app.core.exceptions import BadRequestError
from app.core.vault import seal, unseal
from app.db.models.network_connection import NetworkConnection
from app.db.session import get_worker_db_context
from app.repositories import network_connection_repo
from app.services.network_connections.authority import tailscale_enabled_for_org
from app.services.network_connections.broker import BrokerFailure, TailscaleBroker
from app.services.network_connections.protocol import (
    HEARTBEAT_SECONDS,
    LEASE_SECONDS,
    MAX_FRAME_BYTES,
    SMB_FRAME_ADAPTER,
    CompleteFrame,
    ErrorFrame,
    NodeState,
    SmbDataFrame,
    SmbDoneFrame,
    SmbEntriesFrame,
    SmbEntry,
    SmbFailedFrame,
    SmbReadyFrame,
    StateFrame,
    StatusFrame,
)
from app.services.network_connections.secrets import connection_scope, write_key_version

CONNECT_SECONDS = 75
REQUEST_SECONDS = 330
MAX_DIRECTORY_ENTRIES = 10_000

_UNAVAILABLE = (
    "The network share could not be read. Check the network connection and run the sync again."
)
_BUSY = "The network connection is busy with another task. Run the sync again later."
_CODES = {
    "peer_unavailable": "The selected device is not available on this network connection.",
    "smb_unreachable": "The selected device did not answer on the file sharing port.",
    "smb_refused": "The file server refused the sign-in or the share. Check the credential and share name.",
    "smb_multiple_shares": (
        "This account can see other browseable shares; use a dedicated account whose ACLs allow only this share."
    ),
    "smb_share_boundary_unverified": (
        "The configured share could not be verified among browseable shares. This check cannot see hidden shares; confirm the dedicated account ACLs allow only this share."
    ),
    "smb_writable_account": "This account has write access. Use a dedicated read-only account.",
    "smb_write_check_failed": (
        "The server did not confirm write denial. Check the dedicated read-only account and server settings."
    ),
}
_ENTRY_REASONS = {
    "refused": "the path is a link or is not an allowed name",
    "not_found": "it is no longer on the share",
    "too_large": "it is larger than the file size limit",
    "io_failed": "the file server could not read it",
}


class ShareUnavailableError(BadRequestError):
    """The share as a whole cannot be read now; the message is safe to store."""

    message = _UNAVAILABLE


class ShareEntryError(BadRequestError):
    """One path was refused or failed; `reason` is one of the broker's fixed codes."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(
            message=f"A file on the share was not read: {_ENTRY_REASONS[reason]}.",
            details={"reason": reason},
        )


def connection_problem(row: NetworkConnection | None, peer_id: str) -> str | None:
    """Why this connection cannot back a share source now, or `None` if it can."""
    if row is None or row.scope != "org":
        return "The organization network connection for this source does not exist."
    if row.desired_state == "revoked":
        return "The network connection was revoked."
    if row.desired_state != "active":
        return "The network connection is paused."
    if row.auth_state != "authenticated" or row.state_payload is None:
        return "The network connection is not signed in."
    if not any(peer.get("id") == peer_id for peer in row.peers):
        return "The selected device is not on this network connection."
    return None


@dataclass(frozen=True)
class SmbTarget:
    peer_id: str
    share: str
    username: str = field(repr=False)
    password: SecretStr
    domain: str = field(repr=False)


@dataclass
class _Pending:
    id: int
    done: asyncio.Future[bool]
    sink: Callable[[bytes], None] | None = None
    max_bytes: int = 0
    received: int = 0
    entries: list[SmbEntry] = field(default_factory=list)
    error: Exception | None = None


class SmbShare(TailscaleBroker):
    """One child, one lease and one request at a time.

    A background task owns the child's output and renews the lease, because the
    caller spends minutes parsing and embedding between two requests.
    """

    def __init__(
        self,
        *,
        organization_id: UUID,
        connection_id: UUID,
        target: SmbTarget,
        authorize: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(settings.TAILSCALE_BROKER_PATH)
        self.organization_id = organization_id
        self.connection_id = connection_id
        self.target = target
        self._authorize = authorize
        self.lease_id = uuid4()
        self._generation: int | None = None
        self._node_id: str | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._pump: asyncio.Task[None] | None = None
        self._ready: asyncio.Future[None] | None = None
        self._pending: _Pending | None = None
        self._failure: ShareUnavailableError | None = None
        self._lock = asyncio.Lock()
        self._next_id = 0
        self._sequence = 0

    async def open(self) -> None:
        if not settings.TAILSCALE_ENABLED or not self.available():
            raise ShareUnavailableError(
                message="Network connections are not enabled on this worker."
            )
        state = await self._claim()
        try:
            self._process = await self.spawn()
            await self._bounded(self._renew)
            await self._send(
                {
                    "version": 1,
                    "type": "start",
                    "connection_id": str(self.connection_id),
                    "hostname": f"t3os-{self.connection_id.hex[:20]}",
                    "mode": "smb",
                    "state": state.wire_state(),
                    "smb": {
                        "peer_id": self.target.peer_id,
                        "share": self.target.share,
                        "username": self.target.username,
                        "password": self.target.password.get_secret_value(),
                        "domain": self.target.domain,
                    },
                }
            )
            self._ready = asyncio.get_running_loop().create_future()
            self._pump = asyncio.create_task(self._consume(self._process))
            async with asyncio.timeout(CONNECT_SECONDS):
                await self._ready
        except BrokerFailure, TimeoutError:
            await self.close()
            raise ShareUnavailableError from None
        except BaseException:
            await self.close()
            raise

    async def list(self, path: str) -> tuple[builtins.list[SmbEntry], bool]:
        """The entries of one directory, and whether the broker left any out."""
        pending, truncated = await self._request({"type": "list", "path": path})
        return pending.entries, truncated

    async def read(self, path: str, *, max_bytes: int, sink: Callable[[bytes], None]) -> None:
        await self._request(
            {"type": "read", "path": path, "max_bytes": max_bytes}, sink=sink, max_bytes=max_bytes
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
        if self._generation is not None:
            async with get_worker_db_context() as db:
                await network_connection_repo.release_lease(
                    db,
                    organization_id=self.organization_id,
                    connection_id=self.connection_id,
                    lease_id=self.lease_id,
                    expected_policy_generation=self._generation,
                )
            self._generation = None

    async def _claim(self) -> NodeState:
        if self._authorize is not None:
            await self._authorize()
        async with get_worker_db_context() as db:
            row = await network_connection_repo.get_by_id(
                db,
                organization_id=self.organization_id,
                connection_id=self.connection_id,
                for_update=True,
            )
            if not await tailscale_enabled_for_org(db, self.organization_id):
                raise ShareUnavailableError(
                    message="Tailscale is not enabled for this organization."
                )
            problem = connection_problem(row, self.target.peer_id)
            if row is None or problem is not None:
                raise ShareUnavailableError(message=problem or _UNAVAILABLE)
            # connection_problem refuses an absent payload before lease admission.
            payload = row.state_payload
            assert payload is not None
            if row.runtime_state != "stopped" or (
                await network_connection_repo.claim_lease(
                    db,
                    organization_id=self.organization_id,
                    connection_id=self.connection_id,
                    lease_id=self.lease_id,
                    expected_policy_generation=row.policy_generation,
                    desired_state="active",
                    lease_seconds=LEASE_SECONDS,
                )
                is None
            ):
                raise ShareUnavailableError(message=_BUSY)
            state = NodeState.model_validate_json(
                unseal(
                    payload,
                    scope=connection_scope(row),
                    key_version=row.secret_key_version,
                )
            )
            generation = row.policy_generation
            self._node_id = row.node_id
        self._generation = generation
        return state

    async def _renew(self) -> None:
        if not settings.TAILSCALE_ENABLED:
            raise ShareUnavailableError(message="Network connections are disabled on this worker.")
        if self._authorize is not None:
            await self._authorize()
        async with get_worker_db_context() as db:
            if not await tailscale_enabled_for_org(db, self.organization_id):
                raise ShareUnavailableError(
                    message="Tailscale is not enabled for this organization."
                )
            row = await network_connection_repo.get_by_id(
                db, organization_id=self.organization_id, connection_id=self.connection_id
            )
            problem = connection_problem(row, self.target.peer_id)
            if problem is not None:
                raise ShareUnavailableError(message=problem)
            if self._generation is None or not await network_connection_repo.renew_lease(
                db,
                organization_id=self.organization_id,
                connection_id=self.connection_id,
                lease_id=self.lease_id,
                expected_policy_generation=self._generation,
                desired_state="active",
                lease_seconds=LEASE_SECONDS,
            ):
                raise ShareUnavailableError(
                    message="The network connection changed while the share was being read."
                )

    async def _persist(self, frame: StateFrame) -> None:
        async with get_worker_db_context() as db:
            row = await network_connection_repo.get_by_id(
                db,
                organization_id=self.organization_id,
                connection_id=self.connection_id,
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
                organization_id=self.organization_id,
                connection_id=self.connection_id,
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

    async def _request(
        self,
        frame: dict[str, object],
        *,
        sink: Callable[[bytes], None] | None = None,
        max_bytes: int = 0,
    ) -> tuple[_Pending, bool]:
        async with self._lock:
            if self._failure is not None:
                raise self._failure
            await self.check_authority()
            self._next_id += 1
            pending = _Pending(
                id=self._next_id,
                done=asyncio.get_running_loop().create_future(),
                sink=sink,
                max_bytes=max_bytes,
            )
            self._pending = pending
            try:
                await self._send({**frame, "id": pending.id})
                async with asyncio.timeout(REQUEST_SECONDS):
                    truncated = await asyncio.shield(pending.done)
            except BrokerFailure, TimeoutError:
                self._failure = ShareUnavailableError()
                raise self._failure from None
            finally:
                self._pending = None
            return pending, truncated

    async def check_authority(self) -> None:
        """Fence reads and downstream writes on the current binding and lease."""
        if self._failure is not None:
            raise self._failure
        await self._bounded(self._renew)

    async def _consume(self, process: asyncio.subprocess.Process) -> None:
        try:
            await self._receive_share(process)
        except ShareUnavailableError as exc:
            self._fail(exc)
        except Exception:
            # Frame contents and driver errors can carry node state; neither is kept.
            self._fail(ShareUnavailableError())

    def _fail(self, failure: ShareUnavailableError) -> None:
        self._failure = failure
        if self._ready is not None and not self._ready.done():
            self._ready.set_exception(failure)
        if self._pending is not None and not self._pending.done.done():
            self._pending.done.set_exception(failure)

    async def _receive_share(self, process: asyncio.subprocess.Process) -> None:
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
                frame = SMB_FRAME_ADAPTER.validate_json(raw)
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
                    raise ShareUnavailableError(message="The network connection is not signed in.")
                if frame.node_id and self._node_id and frame.node_id != self._node_id:
                    raise ShareUnavailableError(
                        message="The network connection no longer matches its enrolled device."
                    )
            elif isinstance(frame, ErrorFrame):
                raise ShareUnavailableError(message=_CODES.get(frame.code, _UNAVAILABLE))
            elif isinstance(frame, CompleteFrame):
                raise BrokerFailure("runtime_disconnected")
            elif isinstance(frame, SmbReadyFrame):
                if self._ready is None or self._ready.done():
                    raise BrokerFailure("invalid_runtime_sequence")
                self._ready.set_result(None)
            else:
                self._answer(frame)

    def _answer(
        self, frame: SmbEntriesFrame | SmbDataFrame | SmbDoneFrame | SmbFailedFrame
    ) -> None:
        pending = self._pending
        if pending is None or pending.id != frame.id or pending.done.done():
            raise BrokerFailure("invalid_runtime_sequence")
        if isinstance(frame, SmbEntriesFrame):
            pending.entries.extend(frame.entries)
            if len(pending.entries) > MAX_DIRECTORY_ENTRIES:
                raise BrokerFailure("invalid_runtime_response")
        elif isinstance(frame, SmbDataFrame):
            self._take(pending, frame.data)
        elif isinstance(frame, SmbFailedFrame):
            pending.done.set_exception(ShareEntryError(frame.code))
        elif pending.error is not None:
            pending.done.set_exception(pending.error)
        else:
            pending.done.set_result(frame.truncated)

    @staticmethod
    def _take(pending: _Pending, data: str) -> None:
        try:
            chunk = base64.b64decode(data, validate=True)
        except binascii.Error:
            raise BrokerFailure("invalid_runtime_response") from None
        pending.received += len(chunk)
        if pending.sink is None or pending.received > pending.max_bytes:
            raise BrokerFailure("invalid_runtime_response")
        if pending.error is not None:
            return
        try:
            pending.sink(chunk)
        except Exception as exc:
            # The child keeps sending until its `done`; the refusal is raised then.
            pending.error = exc
