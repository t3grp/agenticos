"""What the Overview page keeps for one person: who they talk to there, and how their work is grouped.

The page shows the person's own chats and delegated tasks beside one ongoing chat
with the agent they chose. The chats themselves are ordinary conversations; these
tables hold only what the page adds to them. All three are derived and personal:
deleting the person, the organization or a chat takes its rows along.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy import false as sql_false
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class OverviewProfile(Base, TimestampMixin):
    """One person's Overview in one organization, created the first time they open it."""

    __tablename__ = "overview_profiles"
    __table_args__ = (Index("overview_profiles_opened_idx", "opened_at"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("agents.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    """The agent they talk to on the page; null means the organization's starter agent."""
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    """When they last opened it. Background work stops for a page nobody opens."""
    sorted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    """When a model was last asked to group their chats, whether or not it answered."""
    sort_failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    """How many of those calls in a row gave no answer. Each one doubles the wait."""
    followed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    """When a model last read their private chats for follow-ups, whether or not it answered."""
    follow_failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    """How many of those readings in a row gave no answer, as `sort_failures` counts."""

    def __repr__(self) -> str:
        return f"<OverviewProfile(org={self.organization_id}, user={self.user_id})>"


class OverviewGroup(Base, TimestampMixin):
    """A topic their chats were grouped under, and why."""

    __tablename__ = "overview_groups"
    __table_args__ = (
        UniqueConstraint("organization_id", "user_id", "name", name="uq_overview_group_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    reason: Mapped[str] = mapped_column(String(200), nullable=False)

    def __repr__(self) -> str:
        return f"<OverviewGroup(id={self.id})>"


class OverviewPlacement(Base, TimestampMixin):
    """Where one chat sits on its owner's page, and what they were already told about it."""

    __tablename__ = "overview_placements"

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    group_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("overview_groups.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    is_sorted: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=sql_false())
    """Whether a model or the person has placed it; one that fits no group stays without one."""
    is_chosen: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=sql_false())
    """Whether the person placed it. A model never moves a chat the person placed."""
    raised_for: Mapped[str | None] = mapped_column(String(80), nullable=True)
    """The pause or failure the agent already told them about, so it is said once."""
    followed_to: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """The `ordinal` of the last message here read for follow-ups, so each is read once."""

    def __repr__(self) -> str:
        return f"<OverviewPlacement(conversation={self.conversation_id}, group={self.group_id})>"
