"""Re-establish authority before each node heartbeat and each target use."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AuthorizationError
from app.core.permissions import AuthContext, Perm
from app.db.models.network_connection import NetworkConnection
from app.db.models.network_target import NetworkTarget
from app.repositories import (
    network_connection_repo,
    network_target_repo,
    organization_repo,
    session_repo,
)
from app.services.access import (
    NETWORK_CONNECTION,
    NETWORK_TARGET,
    member_context,
    resolve_access,
)
from app.services.network_connections.broker import BrokerFailure
from app.worker.jobs import RunNetworkConnection


async def tailscale_enabled_for_org(db: AsyncSession, organization_id: UUID) -> bool:
    """The effective gate (#485): deployment ceiling AND the org parameter.

    Fail-closed: a missing organization, or one that never opted in, is off.
    Callers that settle logout or cleanup do not consult this - turning the
    parameter off must never strand a node identity that needs removing.
    """
    if not settings.TAILSCALE_ENABLED:
        return False
    org = await organization_repo.get_by_id(db, organization_id)
    return org is not None and org.tailscale_enabled is True


async def authorize_node(
    db: AsyncSession, job: RunNetworkConnection, row: NetworkConnection
) -> None:
    desired = "revoked" if job.mode == "logout" else "active"
    if row.policy_generation != job.policy_generation or row.desired_state != desired:
        raise BrokerFailure("authority_revoked")
    if job.mode == "logout":
        return
    # Turning the organization parameter off mid-run withdraws authority at
    # the next heartbeat, like a revoked session; logout above is exempt so
    # cleanup can always settle.
    if not await tailscale_enabled_for_org(db, row.organization_id):
        raise BrokerFailure("authority_revoked")
    if (
        row.enrollment_id != job.enrollment_id
        or row.enrollment_expires_at is None
        or row.enrollment_expires_at <= datetime.now(UTC)
        or row.enrollment_user_id is None
        or row.enrollment_session_id is None
    ):
        raise BrokerFailure("enrollment_expired")
    session = await session_repo.get_by_id(db, row.enrollment_session_id)
    if (
        session is None
        or session.user_id != row.enrollment_user_id
        or not session.is_active
        or session.impersonator_user_id is not None
        or session.expires_at <= datetime.now(UTC)
    ):
        raise BrokerFailure("authority_revoked")
    ctx = await member_context(
        db, organization_id=row.organization_id, user_id=row.enrollment_user_id
    )
    if (
        ctx is None
        or (row.scope == "user" and row.owner_user_id != ctx.user_id)
        or not await resolve_access(
            db, ctx, row, Perm.NETWORKS_MANAGE, resource_type=NETWORK_CONNECTION
        )
    ):
        raise BrokerFailure("authority_revoked")


def connection_problem(row: NetworkConnection | None, peer_id: str) -> str | None:
    """Why this connection cannot reach `peer_id` now, or `None` if it can.

    Liveness only - desired state, sign-in, and the peer still being in the
    last observed snapshot. Who may ask is a separate question, answered by
    grants; this one is the same for a scheduled sync and a shared target.
    """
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
class AuthorizedNetworkTarget:
    """A target and its parent, freshly read and admitted for one action."""

    target: NetworkTarget
    connection: NetworkConnection


async def authorize_target_use(
    db: AsyncSession, ctx: AuthContext, target_id: UUID, action: str
) -> AuthorizedNetworkTarget:
    """Admit one action on one shared target, or refuse generically (#485).

    The execution slices call this immediately before opening anything, so
    every input is re-read fresh: the target, its parent connection, the
    organization parameter inside the deployment ceiling, `networks:use` on
    both rows (a grant on one without the other admits nothing), the action
    being one the target allows, and the parent still being live with the
    peer in its snapshot. Every refusal is the same sentence, so probing
    cannot tell a missing target from one shared with somebody else, a
    paused connection from a revoked grant.
    """
    target = await network_target_repo.get_by_id(
        db, organization_id=ctx.organization_id, target_id=target_id, fresh=True
    )
    connection = (
        await network_connection_repo.get_by_id(
            db,
            organization_id=ctx.organization_id,
            connection_id=target.connection_id,
            fresh=True,
        )
        if target is not None
        else None
    )
    if (
        target is None
        or connection is None
        or connection.scope != "org"
        or action not in target.allowed_actions
        or not await tailscale_enabled_for_org(db, ctx.organization_id)
        or not await resolve_access(
            db, ctx, connection, Perm.NETWORKS_USE, resource_type=NETWORK_CONNECTION
        )
        or not await resolve_access(
            db, ctx, target, Perm.NETWORKS_USE, resource_type=NETWORK_TARGET
        )
        or connection_problem(connection, target.peer_id) is not None
    ):
        raise AuthorizationError(message="This network target is not available")
    return AuthorizedNetworkTarget(target=target, connection=connection)
