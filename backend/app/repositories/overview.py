"""The rows behind one person's Overview page (PostgreSQL async)."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.agent_run import AgentRun, RunStatus
from app.db.models.channel_session import ChannelSession
from app.db.models.conversation import Conversation, Message
from app.db.models.conversation_task import ConversationTask
from app.db.models.overview import OverviewGroup, OverviewPlacement, OverviewProfile

LIVE_RUNS = (
    RunStatus.RUNNING.value,
    RunStatus.AWAITING_APPROVAL.value,
    RunStatus.AWAITING_ANSWER.value,
)


@dataclass(frozen=True)
class OverviewChat:
    """What the page needs of one conversation, without its history."""

    id: UUID
    title: str | None
    work_status: str | None
    active_at: datetime


@dataclass(frozen=True)
class LiveRun:
    id: UUID
    status: str


@dataclass(frozen=True)
class TaskState:
    id: UUID
    status: str


async def get_profile(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID
) -> OverviewProfile | None:
    return await db.get(OverviewProfile, (organization_id, user_id), populate_existing=True)


async def open_profile(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, now: datetime
) -> OverviewProfile:
    """Record that the person is on the page, creating their row the first time."""
    await db.execute(
        insert(OverviewProfile)
        .values(organization_id=organization_id, user_id=user_id, opened_at=now)
        .on_conflict_do_update(
            index_elements=[OverviewProfile.organization_id, OverviewProfile.user_id],
            set_={"opened_at": now},
        )
    )
    profile = await get_profile(db, organization_id=organization_id, user_id=user_id)
    assert profile is not None, "the upsert left a row"
    return profile


async def set_agent(db: AsyncSession, *, profile: OverviewProfile, agent_id: UUID) -> None:
    profile.agent_id = agent_id
    await db.flush()


async def set_sorted_at(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, now: datetime
) -> None:
    await db.execute(
        update(OverviewProfile)
        .where(
            OverviewProfile.organization_id == organization_id, OverviewProfile.user_id == user_id
        )
        .values(sorted_at=now)
    )


async def opened_since(db: AsyncSession, *, since: datetime, limit: int) -> list[tuple[UUID, UUID]]:
    """Organization and person of every page opened since then, most recent first."""
    rows = await db.execute(
        select(OverviewProfile.organization_id, OverviewProfile.user_id)
        .where(OverviewProfile.opened_at >= since)
        .order_by(OverviewProfile.opened_at.desc())
        .limit(limit)
    )
    return [(organization_id, user_id) for organization_id, user_id in rows.all()]


async def list_chats(
    db: AsyncSession,
    *,
    organization_id: UUID,
    user_id: UUID,
    project_ids: Collection[UUID],
    since: datetime,
    limit: int,
) -> list[OverviewChat]:
    """The person's own console chats touched since then, most recent first.

    A chat a bot answers in belongs to its channel, and one an API key or a
    workflow opened is not the person's to follow, as in the chat list. A chat in
    a project they can no longer see is left out with the project.
    """
    active_at = func.coalesce(Conversation.updated_at, Conversation.created_at)
    rows = await db.execute(
        select(Conversation.id, Conversation.title, Conversation.work_status, active_at)
        .where(
            Conversation.organization_id == organization_id,
            Conversation.user_id == user_id,
            Conversation.is_archived.is_(False),
            Conversation.workflow_id.is_(None),
            or_(
                Conversation.origin.is_(None),
                Conversation.origin.not_in(("api", "workflow")),
            ),
            or_(Conversation.project_id.is_(None), Conversation.project_id.in_(project_ids)),
            active_at >= since,
            ~exists().where(ChannelSession.conversation_id == Conversation.id),
        )
        .order_by(active_at.desc(), Conversation.id)
        .limit(limit)
    )
    return [
        OverviewChat(id=id_, title=title, work_status=work_status, active_at=active)
        for id_, title, work_status, active in rows.all()
    ]


async def live_runs(
    db: AsyncSession, conversation_ids: Sequence[UUID], *, organization_id: UUID
) -> dict[UUID, LiveRun]:
    """The run each chat is on now: one waiting on the person before one still working."""
    if not conversation_ids:
        return {}
    rows = await db.execute(
        select(AgentRun.conversation_id, AgentRun.id, AgentRun.status)
        .where(
            AgentRun.organization_id == organization_id,
            AgentRun.conversation_id.in_(conversation_ids),
            AgentRun.parent_run_id.is_(None),
            AgentRun.is_test.is_(False),
            AgentRun.status.in_(LIVE_RUNS),
        )
        .order_by(AgentRun.created_at, AgentRun.id)
    )
    found: dict[UUID, LiveRun] = {}
    for conversation_id, run_id, status in rows.all():
        assert conversation_id is not None, "the query names the conversations it reads"
        held = found.get(conversation_id)
        if held is None or held.status == RunStatus.RUNNING.value:
            found[conversation_id] = LiveRun(id=run_id, status=status)
    return found


async def tasks_by_chat(
    db: AsyncSession, conversation_ids: Sequence[UUID], *, organization_id: UUID, user_id: UUID
) -> dict[UUID, TaskState]:
    """The delegated task each chat was opened for, where it was opened for one."""
    if not conversation_ids:
        return {}
    rows = await db.execute(
        select(ConversationTask.conversation_id, ConversationTask.id, ConversationTask.status)
        .where(
            ConversationTask.organization_id == organization_id,
            ConversationTask.user_id == user_id,
            ConversationTask.conversation_id.in_(conversation_ids),
        )
        .order_by(ConversationTask.created_at, ConversationTask.id)
    )
    return {
        conversation_id: TaskState(id=task_id, status=status)
        for conversation_id, task_id, status in rows.all()
    }


async def refused_chats(db: AsyncSession, conversation_ids: Sequence[UUID]) -> set[UUID]:
    """The chats holding a message a guardrail refused, which no other model may be shown."""
    if not conversation_ids:
        return set()
    return set(
        await db.scalars(
            select(Message.conversation_id)
            .where(
                Message.conversation_id.in_(conversation_ids), Message.guardrail_refused.is_(True)
            )
            .distinct()
        )
    )


async def list_groups(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID
) -> list[OverviewGroup]:
    return list(
        await db.scalars(
            select(OverviewGroup)
            .where(
                OverviewGroup.organization_id == organization_id, OverviewGroup.user_id == user_id
            )
            .order_by(OverviewGroup.created_at, OverviewGroup.id)
        )
    )


async def get_group(
    db: AsyncSession, group_id: UUID, *, organization_id: UUID, user_id: UUID
) -> OverviewGroup | None:
    return await db.scalar(
        select(OverviewGroup).where(
            OverviewGroup.id == group_id,
            OverviewGroup.organization_id == organization_id,
            OverviewGroup.user_id == user_id,
        )
    )


async def ensure_group(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, name: str, reason: str
) -> UUID:
    """The person's group of this name, created when they have none."""
    await db.execute(
        insert(OverviewGroup)
        .values(
            id=uuid4(),
            organization_id=organization_id,
            user_id=user_id,
            name=name,
            reason=reason,
        )
        .on_conflict_do_nothing(constraint="uq_overview_group_name")
    )
    group_id = await db.scalar(
        select(OverviewGroup.id).where(
            OverviewGroup.organization_id == organization_id,
            OverviewGroup.user_id == user_id,
            OverviewGroup.name == name,
        )
    )
    assert group_id is not None, "the insert, or an earlier one, left a row"
    return group_id


async def delete_empty_groups(db: AsyncSession, *, organization_id: UUID, user_id: UUID) -> None:
    await db.execute(
        delete(OverviewGroup).where(
            OverviewGroup.organization_id == organization_id,
            OverviewGroup.user_id == user_id,
            ~exists().where(OverviewPlacement.group_id == OverviewGroup.id),
        )
    )


async def placements(
    db: AsyncSession, conversation_ids: Sequence[UUID], *, user_id: UUID
) -> dict[UUID, OverviewPlacement]:
    if not conversation_ids:
        return {}
    rows = await db.scalars(
        select(OverviewPlacement)
        .where(
            OverviewPlacement.user_id == user_id,
            OverviewPlacement.conversation_id.in_(conversation_ids),
        )
        .execution_options(populate_existing=True)
    )
    return {row.conversation_id: row for row in rows}


async def _still_there(
    db: AsyncSession, conversation_ids: Collection[UUID], *, organization_id: UUID, user_id: UUID
) -> list[UUID]:
    """Those of the person's chats that still exist, held until the placement commits.

    A chat can be deleted while a model reads the list it was on; writing its
    placement anyway would fail the whole batch on the foreign key.
    """
    return list(
        await db.scalars(
            select(Conversation.id)
            .where(
                Conversation.id.in_(conversation_ids),
                Conversation.organization_id == organization_id,
                Conversation.user_id == user_id,
            )
            .order_by(Conversation.id)
            .with_for_update(read=True, key_share=True)
        )
    )


async def place(
    db: AsyncSession,
    conversation_ids: Collection[UUID],
    *,
    organization_id: UUID,
    user_id: UUID,
    group_id: UUID | None,
    chosen: bool,
) -> None:
    """Put these chats in a group, or in none. A model's answer never moves a chosen one."""
    rows = [
        {
            "conversation_id": conversation_id,
            "user_id": user_id,
            "organization_id": organization_id,
            "group_id": group_id,
            "is_sorted": True,
            "is_chosen": chosen,
        }
        for conversation_id in await _still_there(
            db, conversation_ids, organization_id=organization_id, user_id=user_id
        )
    ]
    if not rows:
        return
    statement = insert(OverviewPlacement).values(rows)
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=[OverviewPlacement.conversation_id, OverviewPlacement.user_id],
            set_={"group_id": group_id, "is_sorted": True, "is_chosen": chosen},
            where=None if chosen else OverviewPlacement.is_chosen.is_(False),
        )
    )


async def mark_raised(
    db: AsyncSession, raised: dict[UUID, str], *, organization_id: UUID, user_id: UUID
) -> None:
    """Remember what the person was told about each of these chats."""
    rows = [
        {
            "conversation_id": conversation_id,
            "user_id": user_id,
            "organization_id": organization_id,
            "raised_for": raised[conversation_id],
        }
        for conversation_id in await _still_there(
            db, raised, organization_id=organization_id, user_id=user_id
        )
    ]
    if not rows:
        return
    statement = insert(OverviewPlacement).values(rows)
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=[OverviewPlacement.conversation_id, OverviewPlacement.user_id],
            set_={"raised_for": statement.excluded.raised_for},
        )
    )
