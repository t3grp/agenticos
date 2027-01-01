"""Shared Memory repository: pure data access, no authorization decisions."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.agent import Agent
from app.db.models.group import GroupMember
from app.db.models.shared_memory import (
    MemoryChange,
    MemoryFile,
    MemoryGrant,
    MemoryLease,
    MemoryRecord,
    MemorySpace,
    MemoryType,
)
from app.db.models.user import User


async def get_space(db: AsyncSession, space_id: UUID) -> MemorySpace | None:
    result = await db.execute(select(MemorySpace).where(MemorySpace.id == space_id))
    return result.scalar_one_or_none()


async def get_personal_space(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID
) -> MemorySpace | None:
    result = await db.execute(
        select(MemorySpace).where(
            MemorySpace.organization_id == organization_id,
            MemorySpace.owner_kind == "user",
            MemorySpace.owner_user_id == user_id,
        )
    )
    return result.scalar_one_or_none()


async def get_workspace_space(db: AsyncSession, *, organization_id: UUID) -> MemorySpace | None:
    result = await db.execute(
        select(MemorySpace).where(
            MemorySpace.organization_id == organization_id,
            MemorySpace.owner_kind == "org",
        )
    )
    return result.scalar_one_or_none()


async def create_space(db: AsyncSession, **fields: Any) -> MemorySpace:
    space = MemorySpace(**fields)
    db.add(space)
    await db.flush()
    await db.refresh(space)
    return space


async def list_types(db: AsyncSession, *, space_id: UUID) -> list[MemoryType]:
    result = await db.execute(
        select(MemoryType)
        .where(MemoryType.space_id == space_id, MemoryType.status != "archived")
        .order_by(MemoryType.name)
    )
    return list(result.scalars().all())


async def get_type_by_name(db: AsyncSession, *, space_id: UUID, name: str) -> MemoryType | None:
    result = await db.execute(
        select(MemoryType).where(
            MemoryType.space_id == space_id,
            MemoryType.name == name,
            MemoryType.status != "archived",
        )
    )
    return result.scalar_one_or_none()


async def get_type(db: AsyncSession, type_id: UUID) -> MemoryType | None:
    result = await db.execute(select(MemoryType).where(MemoryType.id == type_id))
    return result.scalar_one_or_none()


async def create_type(db: AsyncSession, **fields: Any) -> MemoryType:
    memory_type = MemoryType(**fields)
    db.add(memory_type)
    await db.flush()
    await db.refresh(memory_type)
    return memory_type


async def lock_record(db: AsyncSession, record_id: UUID) -> None:
    """Lock one record row for the rest of the transaction.

    The lineage lock: claim, reassign and supersession all lock the
    task lineage's root record first, so they serialize instead of
    interleaving into two holders for one logical task.
    """
    await db.execute(select(MemoryRecord.id).where(MemoryRecord.id == record_id).with_for_update())


async def refresh(db: AsyncSession, row: Any) -> None:
    await db.refresh(row)


async def get_record(db: AsyncSession, record_id: UUID) -> MemoryRecord | None:
    result = await db.execute(select(MemoryRecord).where(MemoryRecord.id == record_id))
    return result.scalar_one_or_none()


async def create_record(db: AsyncSession, **fields: Any) -> MemoryRecord:
    record = MemoryRecord(**fields)
    db.add(record)
    await db.flush()
    await db.refresh(record)
    return record


async def list_records(
    db: AsyncSession,
    *,
    space_id: UUID,
    statuses: tuple[str, ...],
    type_id: UUID | None,
    limit: int,
    newest_first: bool = False,
) -> list[MemoryRecord]:
    query = select(MemoryRecord).where(
        MemoryRecord.space_id == space_id, MemoryRecord.status.in_(statuses)
    )
    if type_id is not None:
        query = query.where(MemoryRecord.type_id == type_id)
    if newest_first:
        # `created_at` is transaction time, so records written together
        # tie; the change-feed cursor is the space's true write order.
        cursor = (
            select(func.max(MemoryChange.cursor))
            .where(MemoryChange.record_id == MemoryRecord.id)
            .correlate(MemoryRecord)
            .scalar_subquery()
        )
        query = query.order_by(cursor.desc().nulls_last(), MemoryRecord.id.desc())
    else:
        query = query.order_by(MemoryRecord.created_at, MemoryRecord.id)
    result = await db.execute(query.limit(limit))
    return list(result.scalars().all())


async def get_current_file(db: AsyncSession, *, space_id: UUID, path: str) -> MemoryFile | None:
    result = await db.execute(
        select(MemoryFile).where(
            MemoryFile.space_id == space_id,
            MemoryFile.path == path,
            MemoryFile.status == "current",
        )
    )
    return result.scalar_one_or_none()


async def get_file(db: AsyncSession, file_id: UUID) -> MemoryFile | None:
    result = await db.execute(select(MemoryFile).where(MemoryFile.id == file_id))
    return result.scalar_one_or_none()


async def create_file(db: AsyncSession, **fields: Any) -> MemoryFile:
    memory_file = MemoryFile(**fields)
    db.add(memory_file)
    await db.flush()
    await db.refresh(memory_file)
    return memory_file


async def list_files(
    db: AsyncSession, *, space_id: UUID, statuses: tuple[str, ...], limit: int
) -> list[MemoryFile]:
    result = await db.execute(
        select(MemoryFile)
        .where(MemoryFile.space_id == space_id, MemoryFile.status.in_(statuses))
        .order_by(MemoryFile.path, MemoryFile.version)
        .limit(limit)
    )
    return list(result.scalars().all())


async def list_grants(db: AsyncSession, *, space_id: UUID) -> list[MemoryGrant]:
    result = await db.execute(
        select(MemoryGrant)
        .where(MemoryGrant.space_id == space_id, MemoryGrant.status == "active")
        .order_by(MemoryGrant.created_at, MemoryGrant.id)
    )
    return list(result.scalars().all())


async def list_all_grants(db: AsyncSession, *, space_id: UUID) -> list[MemoryGrant]:
    """Every grant row, proposed and revoked included - the admin's view."""
    result = await db.execute(
        select(MemoryGrant)
        .where(MemoryGrant.space_id == space_id)
        .order_by(MemoryGrant.created_at, MemoryGrant.id)
    )
    return list(result.scalars().all())


async def get_grant(db: AsyncSession, grant_id: UUID) -> MemoryGrant | None:
    result = await db.execute(select(MemoryGrant).where(MemoryGrant.id == grant_id))
    return result.scalar_one_or_none()


async def create_grant(db: AsyncSession, **fields: Any) -> MemoryGrant:
    grant = MemoryGrant(**fields)
    db.add(grant)
    await db.flush()
    await db.refresh(grant)
    return grant


async def user_group_ids(db: AsyncSession, *, user_id: UUID) -> set[UUID]:
    result = await db.execute(select(GroupMember.group_id).where(GroupMember.user_id == user_id))
    return set(result.scalars().all())


async def allocate_cursor(db: AsyncSession, *, space_id: UUID) -> int:
    """The space's next feed cursor, allocated atomically in this transaction."""
    result = await db.execute(
        update(MemorySpace)
        .where(MemorySpace.id == space_id)
        .values(next_cursor=MemorySpace.next_cursor + 1)
        .returning(MemorySpace.next_cursor)
    )
    return int(result.scalar_one())


async def create_change(db: AsyncSession, **fields: Any) -> MemoryChange:
    change = MemoryChange(**fields)
    db.add(change)
    await db.flush()
    await db.refresh(change)
    return change


async def list_changes(
    db: AsyncSession, *, space_id: UUID, since_cursor: int, limit: int
) -> list[MemoryChange]:
    result = await db.execute(
        select(MemoryChange)
        .where(MemoryChange.space_id == space_id, MemoryChange.cursor > since_cursor)
        .order_by(MemoryChange.cursor)
        .limit(limit)
    )
    return list(result.scalars().all())


def grant_is_live(grant: MemoryGrant, *, now: datetime | None = None) -> bool:
    """Whether an active grant has not expired; expiry is checked on every read."""
    if grant.status != "active":
        return False
    return grant.expires_at is None or grant.expires_at > (now or datetime.now(UTC))


async def flush(db: AsyncSession) -> None:
    await db.flush()


async def get_lease(db: AsyncSession, lease_id: UUID) -> MemoryLease | None:
    """One lease, locked: heartbeat and release serialize on its row."""
    result = await db.execute(
        select(MemoryLease).where(MemoryLease.id == lease_id).with_for_update()
    )
    return result.scalar_one_or_none()


async def get_active_lease(
    db: AsyncSession, *, record_id: UUID, for_update: bool = False
) -> MemoryLease | None:
    query = select(MemoryLease).where(
        MemoryLease.record_id == record_id, MemoryLease.status == "active"
    )
    if for_update:
        query = query.with_for_update()
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def try_create_lease(db: AsyncSession, **fields: Any) -> MemoryLease | None:
    """Insert an active lease, or `None` when the record is already held.

    The partial unique index is the arbiter: a concurrent claim that won
    the race makes this insert fail, and the savepoint keeps that failure
    from poisoning the caller's transaction, so the service can answer
    with a conflict naming the holder instead of a database error.
    """
    lease = MemoryLease(**fields)
    try:
        async with db.begin_nested():
            db.add(lease)
            await db.flush()
    except IntegrityError:
        return None
    await db.refresh(lease)
    return lease


async def expire_stale_leases(
    db: AsyncSession,
    *,
    space_id: UUID,
    now: datetime,
    record_id: UUID | None = None,
) -> list[MemoryLease]:
    """End every active lease past its expiry, atomically, and return them.

    One UPDATE decides: of two concurrent sweeps only the one whose
    update matched a row sees it in RETURNING, so the change feed gets
    exactly one `lease.expired` per lease.
    """
    query = (
        update(MemoryLease)
        .where(
            MemoryLease.space_id == space_id,
            MemoryLease.status == "active",
            MemoryLease.expires_at <= now,
        )
        .values(status="expired", ended_at=now)
        .returning(MemoryLease)
    )
    if record_id is not None:
        query = query.where(MemoryLease.record_id == record_id)
    result = await db.execute(query)
    return list(result.scalars().all())


async def list_leases(
    db: AsyncSession, *, space_id: UUID, statuses: tuple[str, ...], limit: int
) -> list[MemoryLease]:
    result = await db.execute(
        select(MemoryLease)
        .where(MemoryLease.space_id == space_id, MemoryLease.status.in_(statuses))
        .order_by(MemoryLease.expires_at, MemoryLease.id)
        .limit(limit)
    )
    return list(result.scalars().all())


async def user_exists(db: AsyncSession, user_id: UUID) -> bool:
    result = await db.execute(select(User.id).where(User.id == user_id))
    return result.scalar_one_or_none() is not None


async def agent_exists(db: AsyncSession, agent_id: UUID) -> bool:
    result = await db.execute(select(Agent.id).where(Agent.id == agent_id))
    return result.scalar_one_or_none() is not None
