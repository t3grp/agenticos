"""The Overview page: one ongoing chat with an agent, beside the person's work in groups."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field

from app.schemas.base import BaseSchema
from app.schemas.conversation import ConversationAgent

OverviewStatus = Literal["needs_you", "stopped", "working", "open", "done"]
OverviewSorting = Literal["on", "off", "opted_out"]


class OverviewItem(BaseSchema):
    """One of the person's chats, and where its work stands."""

    conversation_id: UUID
    title: str | None = Field(description="Null until the chat has been given a title.")
    status: OverviewStatus = Field(
        description=(
            "`needs_you` waits on an approval or an answer, `stopped` is a delegated task that "
            "failed or was interrupted, `working` is running now, `done` was finished or marked "
            "done, and `open` is any other chat."
        )
    )
    waiting_for: Literal["approval", "answer"] | None = None
    is_task: bool = Field(description="Whether the chat was opened for a delegated task.")
    group_id: UUID | None = None
    agents: list[ConversationAgent] = Field(default_factory=list)
    active_at: datetime


class OverviewGroupRead(BaseSchema):
    id: UUID
    name: str
    reason: str


class FollowUpRead(BaseSchema):
    """Something the person said they would do, and is not settled yet."""

    id: UUID
    title: str
    offer: str = Field(description="What an agent could prepare for it; empty when nothing.")
    quote: str = Field(description="The person's own words it was read from.")
    conversation_id: UUID = Field(description="The chat they said it in.")
    said_at: datetime
    due_at: datetime | None
    is_all_day: bool = Field(description="They named a day and no time, so only the day counts.")
    remind_at: datetime | None = Field(
        description="When the agent checks in next; null once it did."
    )


class FollowUpStatusChoice(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    status: Literal["open", "done", "dismissed"] = Field(
        description="`open` takes a done or dismissed one back."
    )


class FollowUpSnooze(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    until: Literal["later", "tomorrow", "next_week"] = Field(
        description=(
            "When to check in again: in three hours, or as the person's next day or next "
            "week starts, on their own clock and working hours."
        )
    )


class OverviewRead(BaseSchema):
    agent_id: UUID | None = Field(
        description="The agent the person talks to on the page; null when they may run none yet."
    )
    conversation_id: UUID | None = Field(
        description="Their ongoing chat with that agent; null until the page was opened."
    )
    sorting: OverviewSorting = Field(
        description=(
            "Whether new chats are grouped by a model. `off` where the organization has "
            "proactivity off or no model for it, `opted_out` where the person turned it off."
        )
    )
    follow_ups: list[FollowUpRead] = Field(
        description="What the person said they would do, the soonest due first."
    )
    groups: list[OverviewGroupRead]
    items: list[OverviewItem]


class OverviewAgentUpdate(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    agent_id: UUID


class OverviewMove(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    group_id: UUID | None = Field(description="Null takes the chat out of its group.")
