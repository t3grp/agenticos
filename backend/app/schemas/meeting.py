"""Detected meetings, the per-account opt-in and uploaded recordings (#457)."""

from datetime import datetime
from uuid import UUID

from app.db.models.meeting import JoinProvider, MeetingProvider, MeetingStatus
from app.schemas.base import BaseSchema


class MeetingRead(BaseSchema):
    id: UUID
    connection_id: UUID
    provider: MeetingProvider
    external_id: str
    subject: str
    starts_at: datetime
    ends_at: datetime | None
    organizer: str
    attendees: list[str]
    join_url: str
    join_provider: JoinProvider | None
    location: str
    description: str
    url: str
    status: MeetingStatus
    last_seen_at: datetime


class MeetingList(BaseSchema):
    items: list[MeetingRead]
    total: int


class MeetingAccountRead(BaseSchema):
    """One connected calendar account and whether its sync is opted in."""

    connection_id: UUID
    provider: MeetingProvider
    account_email: str | None
    label: str | None
    is_enabled: bool
    last_synced_at: datetime | None
    last_error: str | None
    consecutive_failures: int


class MeetingSettingsRead(BaseSchema):
    meetings_enabled: bool
    accounts: list[MeetingAccountRead]


class MeetingSyncUpdate(BaseSchema):
    is_enabled: bool


class MeetingSyncResult(BaseSchema):
    synced_accounts: int
    failed_accounts: int
    meetings: int


class MeetingAction(BaseSchema):
    """One action the minutes agent heard assigned."""

    task: str
    owner: str | None = None
    due: str | None = None


class MeetingMinutes(BaseSchema):
    """The minutes agent's answer: only what the transcript states."""

    summary: str
    decisions: list[str] = []
    actions: list[MeetingAction] = []
    open_questions: list[str] = []


class RecordingRead(BaseSchema):
    """One uploaded recording, without its transcript (the list's shape)."""

    id: UUID
    meeting_id: UUID | None
    title: str
    meeting_at: datetime | None
    filename: str
    mime_type: str
    size_bytes: int
    duration_seconds: float | None
    status: str
    chunks_total: int
    chunks_done: int
    provider: str | None
    model: str | None
    summary: MeetingMinutes | None
    minutes_table_id: UUID | None
    minutes_record_id: UUID | None
    minutes_error: str | None
    error_stage: str | None
    error_reason: str | None
    audio_deleted_at: datetime | None
    retention_delete_after: datetime | None
    created_at: datetime


class RecordingDetail(RecordingRead):
    """One recording with its transcript, for the person who uploaded it."""

    transcript: str | None


class RecordingList(BaseSchema):
    items: list[RecordingRead]
    total: int


class RecordingSettingsRead(BaseSchema):
    """Where minutes land and how long audio is kept, for this organization."""

    meetings_enabled: bool
    minutes_table_id: UUID | None
    minutes_columns: dict[str, str]
    retention_days: int
    max_upload_mb: int
    transcription_configured: bool


class RecordingSettingsUpdate(BaseSchema):
    """An Owner or Admin's recording settings; absent fields stay as they are."""

    minutes_table_id: UUID | None = None
    minutes_columns: dict[str, str] | None = None
    retention_days: int | None = None
