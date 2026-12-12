"""Meeting syncs and detected meetings (#457).

Every read is filtered by organization and user together: a meeting is its
owner's calendar, and there is no view of anybody else's.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.meeting import (
    Meeting,
    MeetingBot,
    MeetingConsentRecord,
    MeetingRecording,
    MeetingSync,
)
from app.db.models.organization import OrganizationMember
from app.db.models.user import User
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


# --- Uploaded recordings (#457, slice 2) -------------------------------------
# Same rule as meetings: organization and user together on every read a
# person makes. The worker reads by id and organization, the scope its job
# payload carries.



async def get_meeting(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, meeting_id: UUID
) -> Meeting | None:
    result = await db.execute(
        select(Meeting).where(
            Meeting.id == meeting_id,
            Meeting.organization_id == organization_id,
            Meeting.user_id == user_id,
        )
    )
    return result.scalar_one_or_none()


async def add_recording(db: AsyncSession, recording: MeetingRecording) -> MeetingRecording:
    db.add(recording)
    await db.flush()
    await db.refresh(recording)
    return recording


async def get_recording(
    db: AsyncSession, *, organization_id: UUID, recording_id: UUID, user_id: UUID | None = None
) -> MeetingRecording | None:
    query = select(MeetingRecording).where(
        MeetingRecording.id == recording_id,
        MeetingRecording.organization_id == organization_id,
    )
    if user_id is not None:
        query = query.where(MeetingRecording.user_id == user_id)
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def list_recordings(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, limit: int = 50
) -> list[MeetingRecording]:
    result = await db.execute(
        select(MeetingRecording)
        .where(
            MeetingRecording.organization_id == organization_id,
            MeetingRecording.user_id == user_id,
        )
        .order_by(MeetingRecording.created_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def update_recording(
    db: AsyncSession, recording: MeetingRecording, **values: Any
) -> MeetingRecording:
    for name, value in values.items():
        setattr(recording, name, value)
    await db.flush()
    await db.refresh(recording)
    return recording


async def list_retention_due(
    db: AsyncSession, *, now: datetime, limit: int = 200
) -> list[MeetingRecording]:
    """Recordings with any retention deadline passed and content remaining.

    Audio only once a transcript exists or the recording has ended: a
    0-day retention means "delete after transcription", never before it.
    Legal hold and excluded recordings are skipped here and again in the
    sweep's own rule, so neither layer alone can delete held content.
    """
    audio_due = (
        MeetingRecording.storage_path.is_not(None)
        & MeetingRecording.retention_delete_after.is_not(None)
        & (MeetingRecording.retention_delete_after <= now)
        & (
            MeetingRecording.transcript.is_not(None)
            | MeetingRecording.status.in_(("done", "failed"))
        )
    )
    transcript_due = (
        MeetingRecording.transcript.is_not(None)
        & MeetingRecording.transcript_delete_after.is_not(None)
        & (MeetingRecording.transcript_delete_after <= now)
    )
    minutes_due = (
        (MeetingRecording.summary.is_not(None) | MeetingRecording.minutes_record_id.is_not(None))
        & MeetingRecording.minutes_delete_after.is_not(None)
        & (MeetingRecording.minutes_delete_after <= now)
    )
    result = await db.execute(
        select(MeetingRecording)
        .where(
            MeetingRecording.legal_hold.is_(False),
            MeetingRecording.status != "excluded",
            or_(audio_due, transcript_due, minutes_due),
        )
        .order_by(MeetingRecording.created_at)
        .limit(limit)
    )
    return list(result.scalars().all())


async def set_recording_settings(
    db: AsyncSession,
    org: Organization,
    *,
    minutes_table_id: UUID | None,
    minutes_columns: dict[str, str],
    retention_days: int,
    transcript_retention_days: int | None = None,
    minutes_retention_days: int | None = None,
    default_visibility: str = "owner",
) -> Organization:
    org.meeting_minutes_table_id = minutes_table_id
    org.meeting_minutes_columns = minutes_columns
    org.meeting_recording_retention_days = retention_days
    org.meeting_transcript_retention_days = transcript_retention_days
    org.meeting_minutes_retention_days = minutes_retention_days
    org.meeting_recording_visibility = default_visibility
    await db.flush()
    await db.refresh(org)
    return org



# --- Meeting bots (#457, slice 3) -------------------------------------------
# Same rule as meetings: organization and user together on every read a
# person makes. The webhook and the worker read by provider bot id and
# organization, the scope their payloads carry.


async def add_bot(db: AsyncSession, bot: MeetingBot) -> MeetingBot:
    db.add(bot)
    await db.flush()
    await db.refresh(bot)
    return bot


async def get_bot_for_meeting(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, meeting_id: UUID
) -> MeetingBot | None:
    result = await db.execute(
        select(MeetingBot).where(
            MeetingBot.meeting_id == meeting_id,
            MeetingBot.organization_id == organization_id,
            MeetingBot.user_id == user_id,
        )
    )
    return result.scalar_one_or_none()


async def get_bot(
    db: AsyncSession, *, organization_id: UUID, bot_id: UUID, user_id: UUID | None = None
) -> MeetingBot | None:
    query = select(MeetingBot).where(
        MeetingBot.id == bot_id,
        MeetingBot.organization_id == organization_id,
    )
    if user_id is not None:
        query = query.where(MeetingBot.user_id == user_id)
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def get_bot_by_provider_id(
    db: AsyncSession, *, organization_id: UUID, provider: str, provider_bot_id: str
) -> MeetingBot | None:
    result = await db.execute(
        select(MeetingBot).where(
            MeetingBot.organization_id == organization_id,
            MeetingBot.provider == provider,
            MeetingBot.provider_bot_id == provider_bot_id,
        )
    )
    return result.scalar_one_or_none()


async def list_bots(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, limit: int = 50
) -> list[MeetingBot]:
    result = await db.execute(
        select(MeetingBot)
        .where(
            MeetingBot.organization_id == organization_id,
            MeetingBot.user_id == user_id,
        )
        .order_by(MeetingBot.join_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def list_due_bots(db: AsyncSession, *, now: datetime, limit: int = 100) -> list[MeetingBot]:
    """Scheduled bots whose join time is near, in organizations still on."""
    result = await db.execute(
        select(MeetingBot)
        .join(Organization, Organization.id == MeetingBot.organization_id)
        .where(
            MeetingBot.status == "scheduled",
            MeetingBot.join_at <= now,
            Organization.meetings_enabled.is_(True),
            Organization.meeting_bot_enabled.is_(True),
        )
        .order_by(MeetingBot.join_at)
        .limit(limit)
    )
    return list(result.scalars().all())


async def update_bot(db: AsyncSession, bot: MeetingBot, **values: Any) -> MeetingBot:
    for name, value in values.items():
        setattr(bot, name, value)
    await db.flush()
    await db.refresh(bot)
    return bot


async def get_recording_by_provider_id(
    db: AsyncSession, *, provider_recording_id: str
) -> MeetingRecording | None:
    result = await db.execute(
        select(MeetingRecording).where(
            MeetingRecording.provider_recording_id == provider_recording_id
        )
    )
    return result.scalar_one_or_none()


async def set_bot_settings(
    db: AsyncSession,
    org: Organization,
    *,
    bot_enabled: bool,
    provider: str,
    region: str,
    bot_name: str,
    api_key_secret_id: UUID | None,
    webhook_secret_id: UUID | None,
    notice_chat_template: str = "",
    notice_email_template: str = "",
) -> Organization:
    org.meeting_bot_enabled = bot_enabled
    org.meeting_bot_provider = provider
    org.meeting_bot_region = region
    org.meeting_bot_name = bot_name
    org.meeting_bot_api_key_secret_id = api_key_secret_id
    org.meeting_bot_webhook_secret_id = webhook_secret_id
    org.meeting_notice_chat_template = notice_chat_template
    org.meeting_notice_email_template = notice_email_template
    await db.flush()
    await db.refresh(org)
    return org
