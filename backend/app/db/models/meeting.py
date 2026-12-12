"""Meetings detected on a person's connected calendar (#457).

Slice 1 detects; slice 2 takes a recording a person uploads themselves;
slice 3 sends a bot to a meeting its owner opted in, per meeting. A `MeetingSync` is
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


RecordingStatus = Literal[
    "uploaded",
    "transcribing",
    "transcribed",
    "summarizing",
    "done",
    "failed",
    # An attendee opted out: content deleted (or held under legal hold),
    # readable by an Owner or Admin alone (#457, slice 5).
    "excluded",
]

CONSENT_VERSION = "2026-12-13"
"""The consent wording an uploader attested to, versioned so a later wording
never rewrites what an earlier upload agreed to."""


class MeetingRecording(Base, TimestampMixin):
    """One uploaded meeting recording and what was made of it (#457, slice 2).

    The audio is the uploader's own file, kept under file storage until its
    retention passes; the transcript and minutes are this row's, and stay
    after the audio goes. `chunk_texts` is the resume point: each chunk's
    text lands as it is transcribed, so a retry never pays for a chunk twice.
    Speaker labels only where the organization's pair diarizes (ElevenLabs
    Scribe): `diarized` records that this recording was transcribed with
    them, and each chunk keeps its segments beside its text. A guessed
    speaker is worse than none, so an undiarized transcript has no labels.
    """

    __tablename__ = "meeting_recordings"
    __table_args__ = (
        Index(
            "ix_meeting_recordings_org_user_created",
            "organization_id",
            "user_id",
            "created_at",
        ),
        Index("ix_meeting_recordings_retention", "retention_delete_after"),
        UniqueConstraint(
            "provider_recording_id", name="uq_meeting_recordings_provider_recording"
        ),
        CheckConstraint(
            "status IN ('uploaded', 'transcribing', 'transcribed', 'summarizing',"
            " 'done', 'failed', 'excluded')",
            name="ck_meeting_recordings_status",
        ),
        CheckConstraint("size_bytes > 0", name="ck_meeting_recordings_size"),
        CheckConstraint("source IN ('upload', 'bot')", name="ck_meeting_recordings_source"),
        CheckConstraint(
            "visibility IN ('owner', 'attendees', 'org')",
            name="ck_meeting_recordings_visibility",
        ),
        CheckConstraint(
            "chunks_total >= 0 AND chunks_done >= 0 AND chunks_done <= chunks_total",
            name="ck_meeting_recordings_chunks",
        ),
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
    # The detected meeting this recording belongs to, when the uploader said
    # so. SET NULL: pruning a past meeting never takes its recording with it.
    meeting_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("meetings.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    meeting_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_seconds: Mapped[float | None] = mapped_column(nullable=True)
    # Null once the audio is deleted (retention, or by hand); the row stays.
    storage_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[RecordingStatus] = mapped_column(
        String(16), nullable=False, default="uploaded", server_default=text("'uploaded'")
    )
    consent_attested_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    consent_attested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    transcript: Mapped[str | None] = mapped_column(Text, nullable=True)
    chunks_total: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    chunks_done: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    # [{"index": 0, "start_seconds": 0, "text": "..."}] in chunk order; a
    # diarized chunk also carries "segments": [{"speaker", "start_seconds",
    # "end_seconds", "text"}], times relative to the chunk.
    chunk_texts: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    # The engine that heard it, as resolved at upload and refreshed by the job.
    provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Whether the pair above was asked to label speakers, as resolved when
    # transcription ran. The transcript's labels, not this flag, are what a
    # reader sees; the flag tells the minutes prompt and the console that
    # labels are there to use.
    diarized: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # The minutes agent's answer, kept whether or not a Minutes table is set.
    summary: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    minutes_table_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("virtual_tables.id", ondelete="SET NULL"), nullable=True
    )
    minutes_record_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    # Why no Minutes record was written, when the minutes themselves are done.
    minutes_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Which stage failed (`transcription`, `summarizing`, ...) and why, in
    # words the uploader can act on. Never provider text, never content.
    error_stage: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    retention_delete_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    audio_deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # How it arrived: a person's own upload, or a bot's recording imported
    # from the provider. The provider recording id is the import's
    # idempotency key - one recording row per provider recording, however
    # many times its webhook arrives.
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default="upload", server_default=text("'upload'")
    )
    provider_recording_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Who may read it besides its owner (#457, slice 5): `owner` alone,
    # the meeting's `attendees`, or the whole `org`; `shared_user_ids`
    # names members explicitly, whatever the visibility. Attendee emails
    # are the calendar's, snapshotted at capture so a later calendar edit
    # never widens or narrows who was in the room.
    visibility: Mapped[str] = mapped_column(
        String(16), nullable=False, default="owner", server_default=text("'owner'")
    )
    attendee_emails: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    shared_user_ids: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    # Transcript and minutes retention, beside the audio deadline above.
    # Null keeps that part; a deadline is set at capture from the
    # organization's settings and is not rewritten when they change.
    transcript_delete_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    minutes_delete_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    transcript_deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    minutes_deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # An Owner or Admin's legal hold suspends retention and deletion;
    # the deadlines stay, so releasing it makes the sweep owe them.
    legal_hold: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    legal_hold_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    legal_hold_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    legal_hold_reason: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", server_default=text("''")
    )
    # An attendee opted out: when, and whether content was deleted or is
    # quarantined under a legal hold (`excluded` status either way).
    excluded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Who queued it, rebuilt as authority when a job runs (see `job_context`).
    created_by_api_key_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )

    def __repr__(self) -> str:
        return f"<MeetingRecording(status={self.status}, size={self.size_bytes})>"


BotStatus = Literal[
    "scheduled",
    "joining",
    "waiting_room",
    "recording",
    "importing",
    "done",
    "join_failed",
    "waiting_room_timeout",
    "provider_error",
    "cancelled",
]
BOT_TERMINAL_STATUSES = ("done", "join_failed", "waiting_room_timeout", "provider_error", "cancelled")


class MeetingBot(Base, TimestampMixin):
    """One bot opted into one detected meeting (#457, slice 3).

    Opting in is per meeting and carries the same consent attestation as an
    upload: the person sending the bot attests participants were told. The
    bot joins under a display name that says it records and posts the notice
    in chat when it is admitted. One bot per meeting; opting out before it
    joins cancels it, and the row stays as the record of what happened.
    """

    __tablename__ = "meeting_bots"
    __table_args__ = (
        UniqueConstraint("meeting_id", name="uq_meeting_bots_meeting"),
        UniqueConstraint(
            "provider", "provider_bot_id", name="uq_meeting_bots_provider_bot"
        ),
        Index("ix_meeting_bots_org_user_created", "organization_id", "user_id", "created_at"),
        Index("ix_meeting_bots_due", "status", "join_at"),
        CheckConstraint("provider IN ('recall', 'fake')", name="ck_meeting_bots_provider"),
        CheckConstraint(
            "status IN ('scheduled', 'joining', 'waiting_room', 'recording',"
            " 'importing', 'done', 'join_failed', 'waiting_room_timeout',"
            " 'provider_error', 'cancelled')",
            name="ck_meeting_bots_status",
        ),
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
    # SET NULL when the detected meeting is pruned; the bot's record stays.
    meeting_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("meetings.id", ondelete="SET NULL"), nullable=True
    )
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    provider_bot_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    provider_recording_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[BotStatus] = mapped_column(
        String(32), nullable=False, default="scheduled", server_default=text("'scheduled'")
    )
    # What participants see: the display name and the chat notice, kept as
    # sent so a later settings change never rewrites what a meeting was told.
    title: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    bot_name: Mapped[str] = mapped_column(String(255), nullable=False)
    notice: Mapped[str] = mapped_column(Text, nullable=False)
    join_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consent_attested_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    consent_attested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    # The slice-2 recording the import made, once it lands.
    recording_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("meeting_recordings.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Why it failed, in words the owner can act on. Never provider text with
    # a URL in it, never meeting content.
    error_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The email-ready notice as prepared at opt-in, beside the chat
    # notice above; the organizer sends it, this row proves its wording.
    notice_email: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''")
    )
    # An attendee opted out: the bot leaves or never joins, and a
    # recording delivered afterwards is excluded, never imported.
    opt_out_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by_api_key_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )

    def __repr__(self) -> str:
        return f"<MeetingBot(provider={self.provider}, status={self.status})>"


class MeetingConsentRecord(Base, TimestampMixin):
    """One consent fact about a meeting, append-only (#457, slice 5).

    Attestations (who said participants consented, under which wording),
    notices (prepared for email, posted in chat), and attendee opt-outs
    and their withdrawal. An attendee is named by the hash of their
    address, never the address; details carry shape only, no content.
    The latest opt-out/withdrawal per attendee is their current state.
    """

    __tablename__ = "meeting_consent_records"
    __table_args__ = (
        Index(
            "ix_meeting_consent_org_meeting",
            "organization_id",
            "meeting_id",
            "created_at",
        ),
        CheckConstraint(
            "kind IN ('attestation', 'notice', 'opt_out', 'opt_out_withdrawn')",
            name="ck_meeting_consent_kind",
        ),
        CheckConstraint(
            "channel IN ('upload', 'bot', 'chat', 'email', 'console')",
            name="ck_meeting_consent_channel",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    meeting_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("meetings.id", ondelete="SET NULL"), nullable=True
    )
    bot_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("meeting_bots.id", ondelete="SET NULL"), nullable=True
    )
    recording_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("meeting_recordings.id", ondelete="SET NULL"),
        nullable=True,
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    attendee_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    consent_version: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default=text("''")
    )
    template_fingerprint: Mapped[str] = mapped_column(
        String(16), nullable=False, default="", server_default=text("''")
    )
    details: Mapped[dict[str, object]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )

    def __repr__(self) -> str:
        return f"<MeetingConsentRecord(kind={self.kind}, channel={self.channel})>"
