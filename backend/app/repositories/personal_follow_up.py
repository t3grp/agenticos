"""What a person said they would do, and which of their chats were read for it (PostgreSQL async)."""

from collections.abc import Collection, Mapping
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, delete, exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.agent_run import AgentRun, RunStatus
from app.db.models.channel_session import ChannelSession
from app.db.models.conversation import Conversation, Message
from app.db.models.conversation_share import ConversationShare
from app.db.models.conversation_task import ConversationTask
from app.db.models.overview import OverviewPlacement, OverviewProfile
from app.db.models.personal_follow_up import FollowUpStatus, PersonalFollowUp


async def unread_chats(
    db: AsyncSession,
    *,
    organization_id: UUID,
    user_id: UUID,
    since: datetime,
    quiet_since: datetime,
) -> dict[UUID, int]:
    """The person's private chats with messages of theirs not read yet, and the newest of each.

    Private means nobody else can read it: no project, no room and no share. A chat
    opened by a routine, an API key, a workflow or for a delegated task is left out,
    because what stands there as the person's message was written by something else.
    So is one still being answered or written in, which is read once it goes quiet.
    """
    rows = await db.execute(
        select(Message.conversation_id, func.max(Message.ordinal))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .outerjoin(
            OverviewPlacement,
            and_(
                OverviewPlacement.conversation_id == Conversation.id,
                OverviewPlacement.user_id == user_id,
            ),
        )
        .where(
            Conversation.organization_id == organization_id,
            Conversation.user_id == user_id,
            Conversation.is_archived.is_(False),
            Conversation.project_id.is_(None),
            Conversation.room_visibility.is_(None),
            Conversation.workflow_id.is_(None),
            Conversation.origin.is_(None),
            Message.role == "user",
            Message.created_at >= since,
            Message.ordinal > func.coalesce(OverviewPlacement.followed_to, 0),
            ~exists().where(ConversationShare.conversation_id == Conversation.id),
            ~exists().where(ChannelSession.conversation_id == Conversation.id),
            ~exists().where(ConversationTask.conversation_id == Conversation.id),
            ~exists().where(
                AgentRun.conversation_id == Conversation.id,
                AgentRun.status == RunStatus.RUNNING.value,
            ),
        )
        .group_by(Message.conversation_id)
        .having(func.max(Message.created_at) <= quiet_since)
    )
    return dict(rows.tuples().all())


async def mark_read(
    db: AsyncSession, read_to: Mapping[UUID, int], *, organization_id: UUID, user_id: UUID
) -> None:
    """Remember how far each of these chats was read. A chat deleted meanwhile is skipped."""
    there = await db.scalars(
        select(Conversation.id)
        .where(Conversation.id.in_(read_to.keys()))
        .order_by(Conversation.id)
        .with_for_update(read=True, key_share=True)
    )
    rows = [
        {
            "conversation_id": conversation_id,
            "user_id": user_id,
            "organization_id": organization_id,
            "followed_to": read_to[conversation_id],
        }
        for conversation_id in there
    ]
    if not rows:
        return
    statement = insert(OverviewPlacement).values(rows)
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=[OverviewPlacement.conversation_id, OverviewPlacement.user_id],
            set_={"followed_to": statement.excluded.followed_to},
        )
    )


async def set_followed_at(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, now: datetime
) -> None:
    """Record a call about to be made, counted as failed until :meth:`clear_failures`."""
    await db.execute(
        update(OverviewProfile)
        .where(
            OverviewProfile.organization_id == organization_id, OverviewProfile.user_id == user_id
        )
        .values(followed_at=now, follow_failures=OverviewProfile.follow_failures + 1)
    )


async def clear_failures(db: AsyncSession, *, organization_id: UUID, user_id: UUID) -> None:
    await db.execute(
        update(OverviewProfile)
        .where(
            OverviewProfile.organization_id == organization_id, OverviewProfile.user_id == user_id
        )
        .values(follow_failures=0)
    )


async def still_said(db: AsyncSession, contents: Mapping[UUID, str]) -> set[UUID]:
    """Those messages that still stand with the same words, held until this commits.

    One can be edited, deleted or shared while a model reads it.
    """
    rows = await db.execute(
        select(Message.id, Message.content)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(
            Message.id.in_(contents.keys()),
            Conversation.project_id.is_(None),
            Conversation.room_visibility.is_(None),
            ~exists().where(ConversationShare.conversation_id == Conversation.id),
        )
        .order_by(Message.id)
        .with_for_update(read=True, key_share=True, of=Message)
    )
    return {message_id for message_id, content in rows.all() if content == contents[message_id]}


async def create(
    db: AsyncSession,
    *,
    organization_id: UUID,
    user_id: UUID,
    message: Message,
    title: str,
    offer: str,
    quote: str,
    due_at: datetime | None,
    is_all_day: bool,
    remind_at: datetime,
) -> PersonalFollowUp:
    row = PersonalFollowUp(
        organization_id=organization_id,
        user_id=user_id,
        conversation_id=message.conversation_id,
        message_id=message.id,
        said_at=message.created_at,
        title=title,
        offer=offer,
        quote=quote,
        due_at=due_at,
        is_all_day=is_all_day,
        remind_at=remind_at,
    )
    db.add(row)
    await db.flush()
    return row


async def list_open(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, limit: int
) -> list[PersonalFollowUp]:
    """What is still open, the soonest due first and what has no date last."""
    return list(
        await db.scalars(
            select(PersonalFollowUp)
            .where(
                PersonalFollowUp.organization_id == organization_id,
                PersonalFollowUp.user_id == user_id,
                PersonalFollowUp.status == FollowUpStatus.OPEN.value,
            )
            .order_by(PersonalFollowUp.due_at.asc().nulls_last(), PersonalFollowUp.said_at)
            .limit(limit)
        )
    )


async def list_settled(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, limit: int
) -> list[PersonalFollowUp]:
    """What was done or dismissed, the latest first."""
    return list(
        await db.scalars(
            select(PersonalFollowUp)
            .where(
                PersonalFollowUp.organization_id == organization_id,
                PersonalFollowUp.user_id == user_id,
                PersonalFollowUp.status != FollowUpStatus.OPEN.value,
            )
            .order_by(PersonalFollowUp.settled_at.desc())
            .limit(limit)
        )
    )


async def delete_settled(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, before: datetime
) -> None:
    await db.execute(
        delete(PersonalFollowUp).where(
            PersonalFollowUp.organization_id == organization_id,
            PersonalFollowUp.user_id == user_id,
            PersonalFollowUp.status != FollowUpStatus.OPEN.value,
            PersonalFollowUp.settled_at < before,
        )
    )


async def due_to_say(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, now: datetime
) -> list[PersonalFollowUp]:
    """The open ones whose time to check in has come, the soonest due first."""
    return list(
        await db.scalars(
            select(PersonalFollowUp)
            .where(
                PersonalFollowUp.organization_id == organization_id,
                PersonalFollowUp.user_id == user_id,
                PersonalFollowUp.status == FollowUpStatus.OPEN.value,
                PersonalFollowUp.remind_at <= now,
            )
            .order_by(PersonalFollowUp.due_at.asc().nulls_last(), PersonalFollowUp.said_at)
        )
    )


async def mark_said(db: AsyncSession, follow_up_ids: Collection[UUID]) -> None:
    await db.execute(
        update(PersonalFollowUp)
        .where(PersonalFollowUp.id.in_(follow_up_ids))
        .values(remind_at=None)
        .execution_options(synchronize_session="fetch")
    )


async def get(
    db: AsyncSession, follow_up_id: UUID, *, organization_id: UUID, user_id: UUID
) -> PersonalFollowUp | None:
    return await db.scalar(
        select(PersonalFollowUp)
        .where(
            PersonalFollowUp.id == follow_up_id,
            PersonalFollowUp.organization_id == organization_id,
            PersonalFollowUp.user_id == user_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def set_status(
    db: AsyncSession, row: PersonalFollowUp, status: FollowUpStatus, *, now: datetime
) -> None:
    row.status = status.value
    row.settled_at = None if status is FollowUpStatus.OPEN else now
    await db.flush()


async def set_remind_at(db: AsyncSession, row: PersonalFollowUp, at: datetime) -> None:
    row.remind_at = at
    await db.flush()


async def move(
    db: AsyncSession,
    row: PersonalFollowUp,
    *,
    due_at: datetime,
    is_all_day: bool,
    remind_at: datetime,
) -> None:
    row.due_at, row.is_all_day, row.remind_at = due_at, is_all_day, remind_at
    await db.flush()
