"""Meeting syncs and detected meetings (#457).

Every read is filtered by organization and user together: a meeting is its
owner's calendar, and there is no view of anybody else's.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.meeting import Meeting, MeetingSync
from app.db.models.organization import Organization


async def get_organization(db: AsyncSession, organization_id: UUID) -> Organization | None:
    result = await db.execute(select(Organization).where(Organization.id == organization_id))
    return result.scalar_one_or_none()


async def list_syncs(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID
) -> list[MeetingSync]:
    result = await db.execute(
        select(MeetingSync).where(
            MeetingSync.organization_id == organization_id,
            MeetingSync.user_id == user_id,
        )
    )
    return list(result.scalars().all())


async def get_sync(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, connection_id: UUID
) -> MeetingSync | None:
    result = await db.execute(
        select(MeetingSync).where(
            MeetingSync.organization_id == organization_id,
            MeetingSync.user_id == user_id,
            MeetingSync.connection_id == connection_id,
        )
    )
    return result.scalar_one_or_none()


async def upsert_sync(
    db: AsyncSession,
    *,
    organization_id: UUID,
    user_id: UUID,
    connection_id: UUID,
    is_enabled: bool,
) -> MeetingSync:
    """The person's opt-in row for one account, created on first use."""
    statement = (
        insert(MeetingSync)
        .values(
            organization_id=organization_id,
            user_id=user_id,
            connection_id=connection_id,
            is_enabled=is_enabled,
        )
        .on_conflict_do_update(
            constraint="uq_meeting_syncs_org_user_connection",
            set_={"is_enabled": is_enabled},
        )
        .returning(MeetingSync)
    )
    result = await db.execute(statement)
    sync = result.scalar_one()
    await db.flush()
    return sync


async def list_enabled_syncs(db: AsyncSession) -> list[MeetingSync]:
    """Every opted-in sync whose organization also has meetings on."""
    result = await db.execute(
        select(MeetingSync)
        .join(Organization, Organization.id == MeetingSync.organization_id)
        .where(MeetingSync.is_enabled.is_(True), Organization.meetings_enabled.is_(True))
        .order_by(MeetingSync.created_at)
    )
    return list(result.scalars().all())


async def list_upcoming(
    db: AsyncSession,
    *,
    organization_id: UUID,
    user_id: UUID,
    start: datetime,
    end: datetime,
) -> list[Meeting]:
    result = await db.execute(
        select(Meeting)
        .where(
            Meeting.organization_id == organization_id,
            Meeting.user_id == user_id,
            Meeting.status == "scheduled",
            Meeting.starts_at >= start,
            Meeting.starts_at < end,
        )
        .order_by(Meeting.starts_at, Meeting.subject, Meeting.id)
    )
    return list(result.scalars().all())


async def upsert_meetings(db: AsyncSession, rows: list[dict[str, Any]]) -> None:
    """Insert or refresh detected occurrences on their unique key."""
    if not rows:
        return
    statement = insert(Meeting).values(rows)
    statement = statement.on_conflict_do_update(
        constraint="uq_meetings_connection_event_start",
        set_={
            column: getattr(statement.excluded, column)
            for column in (
                "organization_id",
                "user_id",
                "provider",
                "subject",
                "ends_at",
                "organizer",
                "attendees",
                "join_url",
                "join_provider",
                "location",
                "description",
                "url",
                "status",
                "last_seen_at",
            )
        },
    )
    await db.execute(statement)
    await db.flush()


async def cancel_unseen(
    db: AsyncSession,
    *,
    organization_id: UUID,
    user_id: UUID,
    connection_id: UUID,
    start: datetime,
    end: datetime,
    seen_at: datetime,
) -> int:
    """Scheduled meetings in the window this read did not see are cancelled.

    A meeting that moved, was deleted or was declined stops appearing; its old
    row is marked rather than deleted so the change is visible, and the prune
    below takes it once it is past.
    """
    result = await db.execute(
        update(Meeting)
        .where(
            Meeting.organization_id == organization_id,
            Meeting.user_id == user_id,
            Meeting.connection_id == connection_id,
            Meeting.status == "scheduled",
            Meeting.starts_at >= start,
            Meeting.starts_at < end,
            Meeting.last_seen_at < seen_at,
        )
        .values(status="cancelled")
    )
    await db.flush()
    return result.rowcount or 0


async def prune_past(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, before: datetime
) -> int:
    """Drop the person's meetings that ended before `before` (starts, if open)."""
    result = await db.execute(
        delete(Meeting).where(
            Meeting.organization_id == organization_id,
            Meeting.user_id == user_id,
            Meeting.starts_at < before,
        )
    )
    await db.flush()
    return result.rowcount or 0


async def delete_for_connection(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, connection_id: UUID
) -> int:
    """Opting out deletes what the account's sync detected."""
    result = await db.execute(
        delete(Meeting).where(
            Meeting.organization_id == organization_id,
            Meeting.user_id == user_id,
            Meeting.connection_id == connection_id,
        )
    )
    await db.flush()
    return result.rowcount or 0
