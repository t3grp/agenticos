"""Computer Workspace pilot: a governed client for the Cloudflare sidecar.

The sidecar Worker (`workers/computer-workspace/`) holds one Durable
Object workspace per (organization, agent thread) on Cloudflare Computer.
This service is the only path from T3OS to it, and it is where the pilot's
governance lives:

- **Off by default, one organization at a time.** Nothing answers until the
  operator sets `COMPUTER_WORKSPACE_ENABLED`, names the sidecar and its
  shared secret, and lists the organization in
  `COMPUTER_WORKSPACE_ORGANIZATION_IDS`. The pilot list holds the T3
  organization only; a client organization is a new decision, not a config
  accident, because workspace files and exec leave this deployment for
  Cloudflare's network.
- **Scoped, short-lived tokens.** Each call mints an HMAC token naming the
  organization, agent, thread and binding level, the one operation and its
  payload digest - and for exec the approved egress allowlist and a unique
  run id the sidecar spends once - expiring in five minutes. The Worker
  derives the workspace from those claims and refuses any call the token
  was not minted for, so approval and the egress ceiling hold at the
  sidecar boundary. Destroy needs a separate operator token; an ordinary
  write token never confers it. The shared secret itself never reaches
  the workspace, the model or a log.
- **No credentials in the workspace.** Writes and exec source are scanned
  with the platform credential detector and refused on a hit. The pilot
  holds no logins, and a file that looks like one does not land.
- **Egress default-deny.** An exec may name hosts only from the operator's
  ceiling (`COMPUTER_WORKSPACE_EGRESS_ALLOWED_HOSTS`, empty by default);
  the Worker enforces the per-exec allowlist at its gateway.
- **Every exec is audited** - command hash and one-line summary, backend,
  egress allowlist, exit code, duration and a cost-estimate field - whether
  it ran, failed at the sidecar, or was refused here.

Shared Memory stays the source of truth. A workspace is a disposable
working set: results are read back through these tools and recorded by the
agent like any other evidence. Publishing a workspace file straight into
Shared Memory is deliberately not in the pilot slice; it needs its own
provenance and secret-scan design on the publish path.
"""

import base64
import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.config import settings
from app.core.exceptions import AuthorizationError, BadRequestError, ValidationError
from app.core.redaction import holds_credential, scrubbed

BindingLevel = Literal["off", "read", "write"]
"""What one agent binding allows in its thread's workspace."""

_TOKEN_TTL_SECONDS = 300
_TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)
_HOST = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
_MAX_CONTENT_CHARS = 100_000
_MAX_SOURCE_CHARS = 100_000


@dataclass(frozen=True)
class WorkspaceActor:
    """Who a workspace call acts for, from the run - never from the model.

    Attributes:
        organization_id: The run's organization; the gate checks it against
            the operator's pilot allowlist.
        agent_id: The running agent.
        thread_id: The conversation, or the agent itself when the run has
            no conversation. One workspace per (organization, thread).
        run_id: The run, for the audit trail.
        user_id: The person the run answers to, when there is one; the
            audit actor.
    """

    organization_id: UUID
    agent_id: UUID
    thread_id: UUID
    run_id: UUID | None = None
    user_id: UUID | None = None


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _canonical(value: Any) -> Any:
    """JSON with integral floats as ints, so both sides digest the same bytes."""
    if isinstance(value, dict):
        return {key: _canonical(entry) for key, entry in value.items()}
    if isinstance(value, list):
        return [_canonical(entry) for entry in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def payload_digest(operation: str, args: dict[str, Any]) -> str:
    """SHA-256 of one operation's canonical payload, as the sidecar computes it."""
    canonical = json.dumps(
        _canonical({"op": operation, "args": args}),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def mint_token(
    actor: WorkspaceActor,
    level: BindingLevel,
    *,
    secret: str,
    now: int,
    operation: str,
    digest: str,
    egress: list[str] | None = None,
    run_id: str | None = None,
) -> str:
    """A five-minute HMAC token for exactly one call, verified by the sidecar.

    The claims bind the workspace (organization, agent, thread), the level,
    the operation and the payload digest - and for exec the approved egress
    allowlist and a unique run id the sidecar spends once. A token minted
    for one call cannot be spent on another, so approval and the egress
    ceiling are enforced at the sidecar boundary, not only here.
    """
    claims: dict[str, Any] = {
        "org": str(actor.organization_id),
        "agent": str(actor.agent_id),
        "thread": str(actor.thread_id),
        "level": level,
        "exp": now + _TOKEN_TTL_SECONDS,
        "op": operation,
        "digest": digest,
    }
    if egress is not None:
        claims["egress"] = egress
    if run_id is not None:
        claims["jti"] = run_id
    payload = _b64(json.dumps(claims, sort_keys=True, separators=(",", ":")).encode())
    signature = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()
    return f"{payload}.{_b64(signature)}"


def _check_path(path: str) -> str:
    if (
        not path.startswith("/workspace")
        or (path != "/workspace" and not path.startswith("/workspace/"))
        or ".." in path.split("/")
        or "\\" in path
        or "\x00" in path
    ):
        raise ValidationError(
            message="Workspace paths sit under /workspace, with no parent segments.",
            details={"path": path},
        )
    return path


def _check_egress(requested: list[str]) -> list[str]:
    """The per-exec allowlist, refused unless the operator ceiling holds it."""
    ceiling = {host.strip().lower() for host in settings.COMPUTER_WORKSPACE_EGRESS_ALLOWED_HOSTS}
    allowlist: list[str] = []
    for host in requested:
        normalized = host.strip().lower()
        if not _HOST.match(normalized):
            raise ValidationError(
                message="Egress hosts are bare host names, like example.com.",
                details={"host": host},
            )
        if normalized not in ceiling:
            raise AuthorizationError(
                message=(
                    "That egress host is not in the operator's allowlist for "
                    "computer workspaces. Run without it, or ask the operator "
                    "to allow it."
                ),
                details={"host": normalized},
            )
        if normalized not in allowlist:
            allowlist.append(normalized)
    return allowlist


class ComputerWorkspaceService:
    """The governed path from an agent run to its thread's workspace.

    Attributes:
        db: The session the exec audit entries are written in.
        transport: An httpx transport for tests; production talks to the
            sidecar URL from settings.
    """

    def __init__(
        self, db: AsyncSession, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.db = db
        self._transport = transport

    def _gate(self, actor: WorkspaceActor, level: BindingLevel, *, writing: bool) -> str:
        """The shared secret, or the refusal that keeps the pilot closed."""
        if level == "off":
            raise AuthorizationError(message="This agent is not bound to a computer workspace.")
        if writing and level != "write":
            raise AuthorizationError(
                message="This agent's computer workspace binding is read-only."
            )
        if not settings.COMPUTER_WORKSPACE_ENABLED:
            raise AuthorizationError(
                message="Computer workspaces are not enabled on this deployment."
            )
        if actor.organization_id not in settings.COMPUTER_WORKSPACE_ORGANIZATION_IDS:
            raise AuthorizationError(
                message="Computer workspaces are not enabled for this organization."
            )
        secret = settings.COMPUTER_WORKSPACE_SHARED_SECRET
        if (
            not settings.COMPUTER_WORKSPACE_SIDECAR_URL
            or secret is None
            or not secret.get_secret_value()
        ):
            raise AuthorizationError(
                message="Computer workspaces are enabled but the sidecar is not configured."
            )
        return secret.get_secret_value()

    async def _call(
        self,
        actor: WorkspaceActor,
        level: BindingLevel,
        *,
        writing: bool,
        operation: str,
        method: str,
        route: str,
        body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        secret = self._gate(actor, level, writing=writing)
        args: dict[str, Any] = body if body is not None else dict(params or {})
        token = mint_token(
            actor,
            level,
            secret=secret,
            now=int(datetime.now(UTC).timestamp()),
            operation=operation,
            digest=payload_digest(operation, args),
            egress=list(body["egress_allowlist"]) if operation == "exec" and body else None,
            run_id=str(uuid4()) if operation == "exec" else None,
        )
        url = settings.COMPUTER_WORKSPACE_SIDECAR_URL.rstrip("/") + route
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=_TIMEOUT) as client:
                response = await client.request(
                    method,
                    url,
                    json=body,
                    params=params,
                    headers={"authorization": f"Bearer {token}"},
                )
        except httpx.HTTPError as exc:
            raise BadRequestError(
                message="The computer workspace sidecar could not be reached.",
                details={"error": type(exc).__name__},
            ) from exc
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if response.status_code != 200 or not isinstance(payload, dict):
            message = payload.get("error") if isinstance(payload, dict) else None
            raise BadRequestError(
                message=scrubbed(str(message)) if message else "The workspace call failed.",
                details={"status": response.status_code},
            )
        return payload

    async def list_files(
        self, actor: WorkspaceActor, level: BindingLevel, *, path: str = "/workspace"
    ) -> dict[str, Any]:
        """The entries under one workspace directory."""
        return await self._call(
            actor,
            level,
            writing=False,
            operation="list_files",
            method="GET",
            route="/v1/workspace/files",
            params={"path": _check_path(path)},
        )

    async def read_file(
        self, actor: WorkspaceActor, level: BindingLevel, *, path: str
    ) -> dict[str, Any]:
        """One workspace file's text."""
        return await self._call(
            actor,
            level,
            writing=False,
            operation="read_file",
            method="GET",
            route="/v1/workspace/file",
            params={"path": _check_path(path)},
        )

    async def write_file(
        self, actor: WorkspaceActor, level: BindingLevel, *, path: str, content: str
    ) -> dict[str, Any]:
        """Write one workspace file, refusing anything that holds a credential."""
        if len(content) > _MAX_CONTENT_CHARS:
            raise ValidationError(message="That file is too large for a computer workspace.")
        if holds_credential(content):
            raise ValidationError(
                message=(
                    "That content holds what looks like a credential. Computer "
                    "workspaces hold no credentials or logins in the pilot."
                )
            )
        return await self._call(
            actor,
            level,
            writing=True,
            operation="write_file",
            method="PUT",
            route="/v1/workspace/file",
            body={"path": _check_path(path), "content": content},
        )

    async def usage(self, actor: WorkspaceActor, level: BindingLevel) -> dict[str, Any]:
        """What this workspace has run and stored, with the cost field unpriced.

        The estimate stays `None` until the pilot measures real Cloudflare
        billing per task; a guessed number in an audit trail is worse than
        an honest gap with the measurement step in the runbook.
        """
        report = await self._call(
            actor,
            level,
            writing=False,
            operation="usage",
            method="GET",
            route="/v1/workspace/usage",
        )
        return {
            **report,
            "container_enabled": settings.COMPUTER_WORKSPACE_CONTAINER_ENABLED,
            "cost_estimate_usd": None,
        }

    async def exec(
        self,
        actor: WorkspaceActor,
        level: BindingLevel,
        *,
        source: str,
        module_input: Any = None,
        egress_hosts: list[str] | None = None,
    ) -> dict[str, Any]:
        """Run one ECMAScript module in the workspace, audited either way.

        Codemode only in the pilot: the container backend is experimental
        upstream and stays behind its flag, off. Approval is the capability
        tool's gate, before this is ever called; the audit here is what
        proves what ran.
        """
        started = time.monotonic()
        allowlist: list[str] = []
        exit_code: int | None = None
        status = "refused"
        try:
            if len(source) > _MAX_SOURCE_CHARS:
                raise ValidationError(message="That module is too large to run in a workspace.")
            if holds_credential(source) or holds_credential(module_input):
                raise ValidationError(
                    message=(
                        "That module holds what looks like a credential. Computer "
                        "workspaces hold no credentials or logins in the pilot."
                    )
                )
            allowlist = _check_egress(egress_hosts or [])
            result = await self._call(
                actor,
                level,
                writing=True,
                operation="exec",
                method="POST",
                route="/v1/workspace/exec",
                body={
                    "backend": "codemode",
                    "source": source,
                    "input": module_input,
                    "egress_allowlist": allowlist,
                },
            )
            exit_code = (
                result.get("exit_code") if isinstance(result.get("exit_code"), int) else None
            )
            status = "completed"
            return result
        finally:
            await record_audit(
                self.db,
                actor_user_id=actor.user_id,
                action="computer_workspace.exec",
                organization_id=actor.organization_id,
                target_type="computer_workspace",
                target_id=str(actor.thread_id),
                details={
                    "agent_id": str(actor.agent_id),
                    "run_id": str(actor.run_id) if actor.run_id else None,
                    "backend": "codemode",
                    "command_sha256": hashlib.sha256(source.encode()).hexdigest(),
                    "command_summary": scrubbed(source.strip().splitlines()[0][:120])
                    if source.strip()
                    else "",
                    "egress_allowlist": allowlist,
                    "exit_code": exit_code,
                    "duration_ms": round((time.monotonic() - started) * 1000),
                    "cost_estimate_usd": None,
                    "status": status,
                },
            )


__all__ = [
    "BindingLevel",
    "ComputerWorkspaceService",
    "WorkspaceActor",
    "mint_token",
    "payload_digest",
]
