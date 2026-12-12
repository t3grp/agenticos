"""Detected meetings, recordings and the meeting bot (#457)."""

from datetime import datetime
from uuid import UUID

from app.db.models.meeting import BotStatus, JoinProvider, MeetingProvider, MeetingStatus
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
    diarized: bool = False
    summary: MeetingMinutes | None
    minutes_table_id: UUID | None
    minutes_record_id: UUID | None
    minutes_error: str | None
    source: str = "upload"
    visibility: str = "owner"
    attendee_emails: list[str] = []
    shared_user_ids: list[str] = []
    legal_hold: bool = False
    legal_hold_reason: str = ""
    excluded_at: datetime | None = None
    transcript_delete_after: datetime | None = None
    minutes_delete_after: datetime | None = None
    transcript_deleted_at: datetime | None = None
    minutes_deleted_at: datetime | None = None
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
    transcript_retention_days: int | None = None
    minutes_retention_days: int | None = None
    default_visibility: str = "owner"
    max_upload_mb: int
    transcription_configured: bool
    transcription_provider: str | None = None
    transcription_model: str | None = None
    # Whether the organization's pair labels speakers in meeting
    # transcripts (ElevenLabs Scribe), as opposed to the recommended
    # Groq default, which does not.
    transcription_diarization: bool = False


class RecordingSettingsUpdate(BaseSchema):
    """An Owner or Admin's recording settings; absent fields stay as they are."""

    minutes_table_id: UUID | None = None
    minutes_columns: dict[str, str] | None = None
    retention_days: int | None = None
    # Absent keeps the setting; null clears it back to keeping that part.
    transcript_retention_days: int | None = None
    minutes_retention_days: int | None = None
    default_visibility: str | None = None


class BotSettingsRead(BaseSchema):
    """The organization's meeting bot, and whether it can actually join.

    Secret fields are vault references (ids) only; `configured` says both
    named keys are still usable, without opening either.
    """

    meetings_enabled: bool
    bot_enabled: bool
    provider: str
    region: str
    bot_name: str
    api_key_secret_id: UUID | None
    webhook_secret_id: UUID | None
    configured: bool
    webhook_path: str
    notice_chat_template: str = ""
    notice_email_template: str = ""
    # The defaults rendered for a sample meeting, so the editor shows
    # what participants read before anything is customized.
    notice_chat_preview: str = ""
    notice_email_preview: str = ""


class BotSettingsUpdate(BaseSchema):
    """An Owner or Admin's bot settings; absent fields stay as they are."""

    bot_enabled: bool | None = None
    provider: str | None = None
    region: str | None = None
    bot_name: str | None = None
    api_key_secret_id: UUID | None = None
    webhook_secret_id: UUID | None = None
    notice_chat_template: str | None = None
    notice_email_template: str | None = None


class MeetingBotRead(BaseSchema):
    id: UUID
    meeting_id: UUID | None
    provider: str
    status: BotStatus
    title: str
    bot_name: str
    notice: str
    notice_email: str = ""
    opt_out_at: datetime | None = None
    join_at: datetime
    recording_id: UUID | None
    error_reason: str | None
    created_at: datetime


class MeetingBotList(BaseSchema):
    items: list[MeetingBotRead]
    total: int


class MeetingBotOptIn(BaseSchema):
    """Send the bot to this meeting; consent attested, as for an upload."""

    consent_attested: bool = False


class RecordingSharingUpdate(BaseSchema):
    """Who may read one recording; its owner alone sets this."""

    visibility: str
    shared_user_ids: list[UUID] = []


class LegalHoldUpdate(BaseSchema):
    """An Owner or Admin's hold on one recording, with its reason."""

    held: bool
    reason: str = ""


class OptOutRead(BaseSchema):
    """What an attendee opt-out did, by stage."""

    action: str
    bot_status: str | None = None
    recording_excluded: bool = False


class MeetingNoticeRead(BaseSchema):
    """The recording notice for one meeting, ready to send or copy."""

    bot_name: str
    chat_notice: str
    email_notice: str


class ConsentRecordRead(BaseSchema):
    """One consent fact; an attendee is a hash, never an address."""

    id: UUID
    meeting_id: UUID | None
    bot_id: UUID | None
    recording_id: UUID | None
    kind: str
    channel: str
    actor_user_id: UUID | None
    attendee_hash: str | None
    consent_version: str
    template_fingerprint: str
    created_at: datetime


class ConsentRecordList(BaseSchema):
    items: list[ConsentRecordRead]
    total: int


class MinutesTableRead(BaseSchema):
    id: UUID
    name: str


class MinutesTableList(BaseSchema):
    items: list[MinutesTableRead]
    total: int


class MinutesColumnRead(BaseSchema):
    id: UUID
    label: str
    type: str
    archived: bool = False


class MinutesTableColumns(BaseSchema):
    table_id: UUID
    name: str
    columns: list[MinutesColumnRead]


class MinutesMappingPreview(BaseSchema):
    """A proposed mapping, checked against the table before it is saved."""

    table_id: UUID
    minutes_columns: dict[str, str]


class MinutesMappingPreviewRead(BaseSchema):
    errors: list[str]
    cells: dict[str, str]
    body: str
