"""Something a person said they would do, kept until they say it is settled.

Read from the person's own private chats and shown on their Overview page. A
follow-up is personal and derived: deleting the person, the organization, the
chat or the message it was read from takes it along.
"""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, String
from sqlalchemy import false as sql_false
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin

TITLE_CHARS = 120
OFFER_CHARS = 200
QUOTE_CHARS = 400


class FollowUpStatus(StrEnum):
    OPEN = "open"
    DONE = "done"
    DISMISSED = "dismissed"


class PersonalFollowUp(Base, TimestampMixin):
    """One promise, reminder or loose end of one person, with where they said it."""

    __tablename__ = "personal_follow_ups"
    __table_args__ = (
        CheckConstraint(
            "status IN ('open', 'done', 'dismissed')", name="ck_personal_follow_up_status"
        ),
        Index(
            "personal_follow_ups_person_status_idx",
            "organization_id",
            "user_id",
            "status",
        ),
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
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("messages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(TITLE_CHARS), nullable=False)
    offer: Mapped[str] = mapped_column(String(OFFER_CHARS), nullable=False, server_default="")
    """One sentence on what the agent could prepare; empty when there is nothing useful."""
    quote: Mapped[str] = mapped_column(String(QUOTE_CHARS), nullable=False)
    """The person's own words it was read from, checked to stand in that message."""
    said_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_all_day: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=sql_false())
    """Whether they named a day and no time. `due_at` is then the end of that working day."""
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=FollowUpStatus.OPEN.value,
        server_default=FollowUpStatus.OPEN.value,
    )
    remind_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    """When to check in next; null once that was said and nothing asked for another."""
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:
        return f"<PersonalFollowUp(id={self.id}, status={self.status}, user={self.user_id})>"
