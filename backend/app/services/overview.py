"""One person's Overview: an ongoing chat with an agent, beside their work in groups.

The page is a reading of what already exists. A chat is an ordinary conversation, its
status comes from the runs and delegated tasks in it, and the ongoing chat is the
person's primary conversation with the agent they chose. What this adds is the
grouping, which a background job does (`app.services.proactive`), and saying in the
ongoing chat, once, that something started waiting on them.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.background import spawn_after_commit
from app.core.exceptions import AuthenticationError, NotFoundError
from app.core.permissions import AuthContext, Perm
from app.db.locks import LockScope, hold_subject
from app.db.models.agent import AgentStatus
from app.db.models.agent_run import RunStatus
from app.repositories import (
    agent_repo,
    conversation_repo,
    organization_repo,
    overview_repo,
    user_repo,
)
from app.repositories.overview import LiveRun, OverviewChat, TaskState
from app.schemas.conversation import ConversationAgent
from app.schemas.overview import (
    OverviewGroupRead,
    OverviewItem,
    OverviewRead,
    OverviewSorting,
    OverviewStatus,
)
from app.services import change_feed
from app.services.agent_registry import AgentRegistryService
from app.services.change_feed import ChangeEvent
from app.services.conversation import ConversationService
from app.services.primary_conversation import PrimaryConversationService
from app.services.proactive import ProactiveService

_STARTER_SLUG = "agenticos"
WINDOW = timedelta(days=30)
MAX_CHATS = 100
# A person back after a week away is told about the newest few, not handed a wall.
MAX_RAISED = 8

WaitingFor = Literal["approval", "answer"]
_WAITING: dict[str, WaitingFor] = {
    RunStatus.AWAITING_APPROVAL.value: "approval",
    RunStatus.AWAITING_ANSWER.value: "answer",
}
_SAYS = {
    "approval": "is waiting for your approval",
    "answer": "has a question for you",
    "stopped": "stopped before it finished",
}
# What Markdown would read as formatting in a title somebody else's text went into.
_ESCAPED = str.maketrans({char: f"\\{char}" for char in "\\`*_[]<>#|~!"})


@dataclass(frozen=True)
class ChatState:
    """One chat with its status, and what makes that status worth saying once."""

    chat: OverviewChat
    status: OverviewStatus
    waiting_for: WaitingFor | None
    is_task: bool
    raise_as: str | None
    """Which of `_SAYS` applies, with the run or task it is about; null when nothing waits."""


def _state(chat: OverviewChat, run: LiveRun | None, task: TaskState | None) -> ChatState:
    waiting_for = None if run is None else _WAITING.get(run.status)
    status: OverviewStatus = "open"
    raise_as: str | None = None
    if run is not None and waiting_for is not None:
        status, raise_as = "needs_you", f"{waiting_for}:{run.id}"
    elif run is not None or (task is not None and task.status in {"queued", "running"}):
        status = "working"
    elif chat.work_status == "done" or (task is not None and task.status == "completed"):
        status = "done"
    elif task is not None and task.status in {"failed", "interrupted"}:
        status, raise_as = "stopped", f"stopped:{task.id}"
    return ChatState(
        chat=chat,
        status=status,
        waiting_for=waiting_for,
        is_task=task is not None,
        raise_as=raise_as,
    )


def _message(waiting: list[ChatState], *, more: int) -> str:
    """What the agent says about chats that started waiting, each linked to itself."""

    def line(state: ChatState) -> str:
        assert state.raise_as is not None, "only a chat with something to raise is listed"
        title = " ".join((state.chat.title or "Untitled chat").split()).translate(_ESCAPED)
        says = _SAYS[state.raise_as.partition(":")[0]]
        return f"[{title}](/chat?id={state.chat.id}) {says}."

    if len(waiting) == 1 and more == 0:
        return line(waiting[0])
    lines = "\n".join(f"- {line(state)}" for state in waiting)
    rest = f"\n\n{more} more are in your list." if more else ""
    return f"{len(waiting) + more} chats need you.\n\n{lines}{rest}"


class OverviewService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    @staticmethod
    def _person(ctx: AuthContext) -> UUID:
        if ctx.user_id is None:
            raise AuthenticationError(message="An Overview belongs to a signed-in person")
        return ctx.user_id

    async def states(self, ctx: AuthContext, *, without: UUID | None = None) -> list[ChatState]:
        """The person's recent chats and where each stands, most recent first.

        `without` is the ongoing chat itself, which the page shows on its own.
        """
        person = self._person(ctx)
        chats = await overview_repo.list_chats(
            self.db,
            organization_id=ctx.organization_id,
            user_id=person,
            project_ids=await ConversationService(self.db).visible_project_ids(
                person, ctx.organization_id, reader=ctx
            ),
            since=datetime.now(UTC) - WINDOW,
            limit=MAX_CHATS,
        )
        chats = [chat for chat in chats if chat.id != without]
        ids = [chat.id for chat in chats]
        runs = await overview_repo.live_runs(self.db, ids, organization_id=ctx.organization_id)
        tasks = await overview_repo.tasks_by_chat(
            self.db, ids, organization_id=ctx.organization_id, user_id=person
        )
        return [_state(chat, runs.get(chat.id), tasks.get(chat.id)) for chat in chats]

    async def _agent_id(self, ctx: AuthContext, chosen: UUID | None) -> UUID | None:
        """The agent on the page: the one they chose, else the starter - if they may run it now."""
        if chosen is None:
            starter = await agent_repo.get_by_slug(
                self.db, _STARTER_SLUG, organization_id=ctx.organization_id
            )
            chosen = None if starter is None else starter.id
        if chosen is None:
            return None
        try:
            agent = await AgentRegistryService(self.db).get(ctx, chosen, perm=Perm.AGENTS_RUN)
        except NotFoundError:
            return None
        published = agent.status == AgentStatus.PUBLISHED.value
        return agent.id if published and agent.current_version_id is not None else None

    async def _sorting(self, ctx: AuthContext) -> OverviewSorting:
        person = await user_repo.get_by_id(self.db, self._person(ctx))
        if person is None or person.proactive_opt_out:
            return "opted_out"
        organization = await organization_repo.get_by_id(self.db, ctx.organization_id)
        enabled = (
            organization is not None
            and organization.proactive_enabled
            and organization.proactive_model_profile_id is not None
        )
        return "on" if enabled else "off"

    async def ongoing(self, ctx: AuthContext) -> tuple[UUID | None, UUID | None]:
        """The agent the person talks to on the page, and their chat with it if one is open."""
        profile = await overview_repo.get_profile(
            self.db, organization_id=ctx.organization_id, user_id=self._person(ctx)
        )
        agent_id = await self._agent_id(ctx, None if profile is None else profile.agent_id)
        if agent_id is None:
            return None, None
        return agent_id, await PrimaryConversationService(self.db).find(ctx, agent_id)

    async def read(self, ctx: AuthContext) -> OverviewRead:
        """The page as it stands. Reading writes nothing; :meth:`open` starts the chat."""
        person = self._person(ctx)
        agent_id, conversation_id = await self.ongoing(ctx)
        states = await self.states(ctx, without=conversation_id)
        ids = [state.chat.id for state in states]
        placed = await overview_repo.placements(self.db, ids, user_id=person)
        agents = await conversation_repo.agents_in_conversations(self.db, ids)
        groups = await overview_repo.list_groups(
            self.db, organization_id=ctx.organization_id, user_id=person
        )
        return OverviewRead(
            agent_id=agent_id,
            conversation_id=conversation_id,
            sorting=await self._sorting(ctx),
            groups=[OverviewGroupRead.model_validate(group) for group in groups],
            items=[
                OverviewItem(
                    conversation_id=state.chat.id,
                    title=state.chat.title,
                    status=state.status,
                    waiting_for=state.waiting_for,
                    is_task=state.is_task,
                    group_id=placed[state.chat.id].group_id if state.chat.id in placed else None,
                    agents=[
                        ConversationAgent.model_validate(agent)
                        for agent in agents.get(state.chat.id, [])
                    ],
                    active_at=state.chat.active_at,
                )
                for state in states
            ],
        )

    async def open(self, ctx: AuthContext) -> OverviewRead:
        """The person is on the page: start their ongoing chat if needed, and look for news."""
        person = self._person(ctx)
        profile = await overview_repo.open_profile(
            self.db, organization_id=ctx.organization_id, user_id=person, now=datetime.now(UTC)
        )
        agent_id = await self._agent_id(ctx, profile.agent_id)
        if agent_id is not None:
            await PrimaryConversationService(self.db).open(ctx, agent_id)
        await ProactiveService(self.db).queue_overview(ctx.organization_id, person)
        return await self.read(ctx)

    async def choose_agent(self, ctx: AuthContext, agent_id: UUID) -> OverviewRead:
        """Talk to this agent on the page from now on. Each agent keeps its own ongoing chat.

        Raises:
            NotFoundError: No such agent, or not one the person may run as published.
        """
        if await self._agent_id(ctx, agent_id) is None:
            raise NotFoundError(message="Agent not found", details={"agent_id": agent_id})
        profile = await overview_repo.open_profile(
            self.db,
            organization_id=ctx.organization_id,
            user_id=self._person(ctx),
            now=datetime.now(UTC),
        )
        await overview_repo.set_agent(self.db, profile=profile, agent_id=agent_id)
        return await self.open(ctx)

    async def move(self, ctx: AuthContext, conversation_id: UUID, group_id: UUID | None) -> None:
        """Put one of the person's chats in a group of theirs. It stays where they put it.

        Raises:
            NotFoundError: The chat or the group is not the caller's.
        """
        person = self._person(ctx)
        conversation = await conversation_repo.get_conversation_by_id(self.db, conversation_id)
        if (
            conversation is None
            or conversation.organization_id != ctx.organization_id
            or conversation.user_id != person
        ):
            raise NotFoundError(
                message="Conversation not found", details={"conversation_id": conversation_id}
            )
        if group_id is not None and (
            await overview_repo.get_group(
                self.db, group_id, organization_id=ctx.organization_id, user_id=person
            )
            is None
        ):
            raise NotFoundError(message="Group not found", details={"group_id": group_id})
        await overview_repo.place(
            self.db,
            [conversation_id],
            organization_id=ctx.organization_id,
            user_id=person,
            group_id=group_id,
            chosen=True,
        )

    async def unraised(self, ctx: AuthContext) -> list[ChatState]:
        """The chats waiting on the person that they have not been told about yet.

        Not the ongoing chat itself, whose own pauses show in it, and none at all while
        there is no such chat to say it in.
        """
        _, conversation_id = await self.ongoing(ctx)
        if conversation_id is None:
            return []
        states = [
            state
            for state in await self.states(ctx, without=conversation_id)
            if state.raise_as is not None
        ]
        placed = await overview_repo.placements(
            self.db, [state.chat.id for state in states], user_id=self._person(ctx)
        )
        return [
            state
            for state in states
            if state.chat.id not in placed or placed[state.chat.id].raised_for != state.raise_as
        ]

    async def raise_waiting(self, ctx: AuthContext) -> int:
        """Say in the ongoing chat what started waiting on the person. Returns how many chats.

        One message for everything new, from the agent they talk to on the page, and
        each pause or failure is said once. No model is called: the message is the
        chats' own titles.
        """
        person = self._person(ctx)
        await hold_subject(self.db, LockScope.OVERVIEW_PER_PERSON, person)
        agent_id, target = await self.ongoing(ctx)
        waiting = await self.unraised(ctx)
        if target is None or not waiting:
            return 0
        await conversation_repo.create_message(
            self.db,
            conversation_id=target,
            role="assistant",
            content=_message(waiting[:MAX_RAISED], more=max(0, len(waiting) - MAX_RAISED)),
            agent_id=agent_id,
        )
        await overview_repo.mark_raised(
            self.db,
            {state.chat.id: state.raise_as for state in waiting if state.raise_as is not None},
            organization_id=ctx.organization_id,
            user_id=person,
        )
        spawn_after_commit(
            self.db,
            change_feed.publish(
                ChangeEvent(
                    organization_id=ctx.organization_id,
                    resource="conversation",
                    id=target,
                    action="updated",
                    surface="run",
                    actor_user_id=person,
                    actor_name=None,
                )
            ),
            name="overview-raised-change",
        )
        return len(waiting)
