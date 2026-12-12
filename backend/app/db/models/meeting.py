"""Meetings detected on a person's connected calendar (#457, slice 1).

Detection only: nothing here joins, records or transcribes. A `MeetingSync` is
one person's opt-in for one connected calendar account in one organization -
off until they switch it on, and the organization has its own switch
(`Organization.meetings_enabled`, also off by default) above it. A `Meeting`
is one occurrence the sync read, keyed by the provider's event id and its
start, so a recurring series is one row per occurrence and a moved meeting is
a new row while the old one is marked cancelled when it stops being seen.
"""

import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin

MeetingProvider = Literal["google_calendar", "outlook_calendar"]
JoinProvider = Literal["zoom", "meet", "teams", "other"]
MeetingStatus = Literal["scheduled", "cancelled"]


class MeetingSync(Base, TimestampMixin):
    """One person's opt-in to sync one connected calendar account here."""

    __tablename__ = "meeting_syncs"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "user_id",
            "connection_id",
            name="uq_meeting_syncs_org_user_connection",
        ),
        CheckConstraint("consecutive_failures >= 0", name="ck_meeting_syncs_consecutive_failures"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # The connected account whose calendar is read; disconnecting it takes the
    # opt-in and its meetings with it.
    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("mcp_connections.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    is_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )

    def __repr__(self) -> str:
        return f"<MeetingSync(user={self.user_id}, enabled={self.is_enabled})>"


class Meeting(Base, TimestampMixin):
    """One calendar occurrence a sync detected, for its owner alone."""

    __tablename__ = "meetings"
    __table_args__ = (
        UniqueConstraint(
            "connection_id", "external_id", "starts_at", name="uq_meetings_connection_event_start"
        ),
        Index("ix_meetings_org_user_starts", "organization_id", "user_id", "starts_at"),
        CheckConstraint(
            "provider IN ('google_calendar', 'outlook_calendar')", name="ck_meetings_provider"
        ),
        CheckConstraint(
            "join_provider IS NULL OR join_provider IN ('zoom', 'meet', 'teams', 'other')",
            name="ck_meetings_join_provider",
        ),
        CheckConstraint("status IN ('scheduled', 'cancelled')", name="ck_meetings_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("mcp_connections.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider: Mapped[MeetingProvider] = mapped_column(String(32), nullable=False)
    # The provider's event id (`iCalUID` / `iCalUId` where it names one).
    external_id: Mapped[str] = mapped_column(String(512), nullable=False)
    subject: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    organizer: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    attendees: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    # An https link only; anything else the calendar carried is dropped at sync.
    join_url: Mapped[str] = mapped_column(String(2048), nullable=False, default="")
    join_provider: Mapped[JoinProvider | None] = mapped_column(String(16), nullable=True)
    location: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    url: Mapped[str] = mapped_column(String(2048), nullable=False, default="")
    status: Mapped[MeetingStatus] = mapped_column(
        String(16), nullable=False, default="scheduled", server_default=text("'scheduled'")
    )
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    def __repr__(self) -> str:
        return f"<Meeting(provider={self.provider}, starts_at={self.starts_at})>"
