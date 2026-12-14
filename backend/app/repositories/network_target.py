"""Tenant-scoped data access for network targets (#485)."""

from collections.abc import Sequence
from typing import TypedDict
from uuid import UUID

from sqlalchemy import and_, false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.network_connection import NetworkConnection
from app.db.models.network_target import NetworkTarget
from app.schemas.network_target import NetworkServiceType, NetworkTargetAction


class NetworkTargetChanges(TypedDict, total=False):
    """Columns an edit may change without changing row ownership."""

    peer_id: str
    hostname: str
    dns_name: str | None
    service_type: NetworkServiceType
    port: int
    path_prefix: str | None
    allowed_actions: list[NetworkTargetAction]
    label: str


async def create(
    db: AsyncSession,
    *,
    organization_id: UUID,
    connection_id: UUID,
    owner_user_id: UUID | None,
    peer_id: str,
    hostname: str,
    dns_name: str | None,
    service_type: NetworkServiceType,
    port: int,
    path_prefix: str | None,
    allowed_actions: list[NetworkTargetAction],
    label: str,
) -> NetworkTarget:
    """Create one private target; sharing is a separate, audited act."""
    target = NetworkTarget(
        organization_id=organization_id,
        connection_id=connection_id,
        owner_user_id=owner_user_id,
        visibility="private",
        peer_id=peer_id,
        hostname=hostname,
        dns_name=dns_name,
        service_type=service_type,
        port=port,
        path_prefix=path_prefix,
        allowed_actions=list(allowed_actions),
        label=label,
    )
    db.add(target)
    await db.flush()
    await db.refresh(target)
    return target


async def get_by_id(
    db: AsyncSession,
    *,
    organization_id: UUID,
    target_id: UUID,
    fresh: bool = False,
) -> NetworkTarget | None:
    """Fetch a row only inside the organization that owns it."""
    result = await db.execute(
        select(NetworkTarget)
        .where(
            NetworkTarget.organization_id == organization_id,
            NetworkTarget.id == target_id,
        )
        .execution_options(populate_existing=fresh)
    )
    return result.scalar_one_or_none()


async def list_visible(
    db: AsyncSession,
    *,
    organization_id: UUID,
    user_id: UUID | None,
    see_all: bool,
    owner_scope: bool,
    shared_scope: bool,
    visible_ids: Sequence[UUID],
    connection_id: UUID | None = None,
    skip: int = 0,
    limit: int = 50,
) -> tuple[list[tuple[NetworkTarget, NetworkConnection]], int]:
    """Targets the caller reaches, each with its parent connection.

    The parent rides along because `can_use` is a property of the pair: a
    `use` grant on the target alone admits nothing without `use` on the
    connection. Only organization connections have targets, and the join
    says so again, so a stray row under a personal connection lists nowhere.
    """
    if user_id is None:
        return [], 0
    if skip < 0 or not 1 <= limit <= 100:
        raise ValueError("Network target pagination is out of range")

    filters = [
        NetworkTarget.organization_id == organization_id,
        NetworkConnection.organization_id == organization_id,
        NetworkConnection.scope == "org",
    ]
    if connection_id is not None:
        filters.append(NetworkTarget.connection_id == connection_id)
    if not see_all:
        visible_to_role = []
        if owner_scope:
            visible_to_role.append(NetworkTarget.owner_user_id == user_id)
        if shared_scope:
            visible_to_role.append(NetworkTarget.visibility == "org")
        if visible_ids:
            visible_to_role.append(NetworkTarget.id.in_(visible_ids))
        filters.append(or_(*visible_to_role) if visible_to_role else false())

    join = and_(
        NetworkConnection.id == NetworkTarget.connection_id,
        NetworkConnection.organization_id == NetworkTarget.organization_id,
    )
    total = await db.scalar(
        select(func.count(NetworkTarget.id)).join(NetworkConnection, join).where(*filters)
    )
    rows = await db.execute(
        select(NetworkTarget, NetworkConnection)
        .join(NetworkConnection, join)
        .where(*filters)
        .order_by(NetworkTarget.created_at.asc(), NetworkTarget.id.asc())
        .offset(skip)
        .limit(limit)
    )
    return [(target, parent) for target, parent in rows.all()], total or 0


async def update(
    db: AsyncSession, *, target: NetworkTarget, changes: NetworkTargetChanges
) -> NetworkTarget:
    for field, value in changes.items():
        setattr(target, field, value)
    await db.flush()
    await db.refresh(target)
    return target


async def delete(db: AsyncSession, *, target: NetworkTarget) -> None:
    await db.delete(target)
    await db.flush()
