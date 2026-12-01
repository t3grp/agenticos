"""Current member and tenant authority for scheduled SMB knowledge sources."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthorizationError, BadRequestError
from app.core.permissions import AuthContext, Perm, Scope
from app.core.secret_kinds import SecretKind
from app.db.models.network_connection import NetworkConnection
from app.db.models.sync_source import SyncSource
from app.repositories import network_connection_repo, organization_secret_repo
from app.services.access import NETWORK_CONNECTION, SECRET, member_context, resolve_access
from app.services.network_connections.smb import connection_problem


def require_smb_source_management(ctx: AuthContext) -> None:
    """Only organization-wide secret managers may configure an SMB source."""
    if not ctx.has_at(Perm.SECRETS_EDIT, Scope.ALL):
        raise AuthorizationError(
            message="Managing SMB knowledge sources requires organization-wide Vault secret management."
        )


async def authorize_smb_binding(
    db: AsyncSession, config: dict[str, object], ctx: AuthContext
) -> NetworkConnection:
    """Require a live organization connection and the caller's networks:use access."""
    connection_id = config.get("connection_id")
    peer_id = config.get("peer_id")
    try:
        parsed_id = UUID(str(connection_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise BadRequestError(message="The SMB source needs a network connection.") from exc
    if not isinstance(peer_id, str) or not peer_id:
        raise BadRequestError(message="The SMB source needs a selected device.")
    row = await network_connection_repo.get_by_id(
        db, organization_id=ctx.organization_id, connection_id=parsed_id, fresh=True
    )
    # Do not reveal the state of a connection that this caller cannot use.
    if (
        row is None
        or row.organization_id != ctx.organization_id
        or row.scope != "org"
        or ctx.user_id is None
        or not await resolve_access(
            db, ctx, row, Perm.NETWORKS_USE, resource_type=NETWORK_CONNECTION
        )
    ):
        raise AuthorizationError(
            message="This source cannot use that organization network connection."
        )
    problem = connection_problem(row, peer_id)
    if problem is not None:
        raise BadRequestError(message=problem)
    return row


async def authorize_smb_source(db: AsyncSession, source: SyncSource) -> NetworkConnection:
    """Recheck the stored binder's membership, connection and Vault secret access."""
    binder = source.network_binding_user_id
    ctx = (
        await member_context(db, organization_id=source.organization_id, user_id=binder)
        if binder is not None
        else None
    )
    if ctx is None:
        raise AuthorizationError(
            message="The member who authorized this SMB source is no longer active."
        )
    if source.secret_id is None:
        raise AuthorizationError(
            message="The member who authorized this SMB source can no longer use its Vault credential."
        )
    secret = await organization_secret_repo.get(
        db, source.secret_id, organization_id=source.organization_id
    )
    if (
        secret is None
        or secret.kind != SecretKind.SMB_ACCOUNT.value
        or secret.usage_scope == "personal"
        or not await resolve_access(db, ctx, secret, Perm.SECRETS_VIEW, resource_type=SECRET)
    ):
        raise AuthorizationError(
            message="The member who authorized this SMB source can no longer use its Vault credential."
        )
    return await authorize_smb_binding(db, source.config, ctx)
