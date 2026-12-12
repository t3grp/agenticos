"""Detected meetings and the per-account opt-in, as the console reads them (#457)."""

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
