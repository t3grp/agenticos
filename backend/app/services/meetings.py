"""Calendar meeting detection: opt-in, sync and the upcoming list (#457).

Slice 1 detects and lists. It never joins, records or transcribes a meeting,
and nothing runs until two switches are on: the organization's
(`Organization.meetings_enabled`, off by default) and the person's, per
connected calendar account. Turning a person's switch off deletes what that
account's sync detected.

The read itself is the calendar portals' shared reader, parameterized by
window: the trigger poll asks for a lead window with somebody else required,
this asks for the next fourteen days and keeps solo events too - a focus block
with a join link is still the person's meeting to see. Cancelled, declined
and all-day events are dropped by the parser in both. A join link is stored
only when it is https.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, NotFoundError
from app.core.permissions import AuthContext
from app.db.models.mcp_connection import McpConnection
from app.db.models.meeting import MeetingProvider, MeetingSync
from app.repositories import mcp_connection_repo, meeting_repo
from app.schemas.meeting import (
    MeetingAccountRead,
    MeetingRead,
    MeetingSettingsRead,
    MeetingSyncResult,
)
from app.services.portals import _calendar
from app.services.portals.google_calendar import fetch_meetings as fetch_google_meetings
from app.services.portals.outlook_calendar import fetch_meetings as fetch_outlook_meetings

logger = logging.getLogger(__name__)

WINDOW_DAYS = 14
"""How far ahead a sync reads, and how far the upcoming list looks."""

PRUNE_AFTER_DAYS = 7
"""Meetings that started more than this long ago are deleted on sync."""

_PROVIDERS: dict[str, MeetingProvider] = {
    "google": "google_calendar",
    "microsoft": "outlook_calendar",
}
"""Connected-account catalog key -> the calendar it carries."""

_CALENDAR_SCOPES: dict[MeetingProvider, frozenset[str]] = {
    "google_calendar": frozenset(
        {
            "https://www.googleapis.com/auth/calendar.events.readonly",
            "https://www.googleapis.com/auth/calendar.readonly",
            "https://www.googleapis.com/auth/calendar",
            "https://www.googleapis.com/auth/calendar.events",
        }
    ),
    "outlook_calendar": frozenset({"Calendars.Read", "Calendars.ReadWrite"}),
}
"""The consented scopes that let an account's calendar be read, per provider.

The same sets the integration catalog names for listing events; an account
connected for mail alone is not read here, and its owner is told to reconnect
rather than the sync failing at the provider every five minutes.
"""


def _provider_of(account: McpConnection) -> MeetingProvider | None:
    return _PROVIDERS.get(account.catalog_key or "")


def _has_calendar_scope(account: McpConnection, provider: MeetingProvider) -> bool:
    return bool(_CALENDAR_SCOPES[provider].intersection(account.granted_scopes or ()))


def meeting_row(
    meeting: _calendar.Meeting,
    *,
    organization_id: UUID,
    user_id: UUID,
    connection_id: UUID,
    provider: MeetingProvider,
    seen_at: datetime,
) -> dict[str, Any]:
    """One detected occurrence as a `meetings` row, join link https or empty."""
    join_url = _calendar.https_url(meeting.join_url)
    return {
        "organization_id": organization_id,
        "user_id": user_id,
        "connection_id": connection_id,
        "provider": provider,
        "external_id": meeting.meeting_id[:512],
        "subject": meeting.subject[:1024],
        "starts_at": meeting.starts_at,
        "ends_at": meeting.ends_at,
        "organizer": meeting.organizer[:512],
        "attendees": list(meeting.attendees),
        "join_url": join_url[:2048],
        "join_provider": _calendar.join_provider(join_url),
        "location": meeting.location[:1024],
        "description": meeting.description,
        "url": _calendar.https_url(meeting.url)[:2048],
        "status": "scheduled",
        "last_seen_at": seen_at,
    }


class MeetingService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def upcoming(self, ctx: AuthContext) -> list[MeetingRead]:
        organization = await meeting_repo.get_organization(self.db, ctx.organization_id)
        if organization is None or not organization.meetings_enabled:
            return []
        now = datetime.now(UTC)
        rows = await meeting_repo.list_upcoming(
            self.db,
            organization_id=ctx.organization_id,
            user_id=ctx.subject_id,
            start=now,
            end=now + timedelta(days=WINDOW_DAYS),
        )
        return [MeetingRead.model_validate(row) for row in rows]

    async def settings(self, ctx: AuthContext) -> MeetingSettingsRead:
        organization = await meeting_repo.get_organization(self.db, ctx.organization_id)
        if organization is None:
            raise NotFoundError(message="Organization not found")
        accounts = await self._calendar_accounts(ctx)
        syncs = {
            sync.connection_id: sync
            for sync in await meeting_repo.list_syncs(
                self.db, organization_id=ctx.organization_id, user_id=ctx.subject_id
            )
        }
        return MeetingSettingsRead(
            meetings_enabled=organization.meetings_enabled,
            accounts=[
                self._account_read(account, syncs.get(account.id)) for account in accounts
            ],
        )

    async def set_sync(
        self, ctx: AuthContext, connection_id: UUID, *, is_enabled: bool
    ) -> MeetingAccountRead:
        """Opt one of the caller's calendar accounts in or out.

        Opting in syncs at once, so the list is not empty until the sweep;
        opting out deletes the meetings that account detected.
        """
        account = await self._owned_calendar_account(ctx, connection_id)
        organization = await meeting_repo.get_organization(self.db, ctx.organization_id)
        if organization is None:
            raise NotFoundError(message="Organization not found")
        if is_enabled and not organization.meetings_enabled:
            raise BadRequestError(message="Meetings are off for this organization")
        sync = await meeting_repo.upsert_sync(
            self.db,
            organization_id=ctx.organization_id,
            user_id=ctx.subject_id,
            connection_id=account.id,
            is_enabled=is_enabled,
        )
        if is_enabled:
            await self._sync_one(sync, account)
        else:
            await meeting_repo.delete_for_connection(
                self.db,
                organization_id=ctx.organization_id,
                user_id=ctx.subject_id,
                connection_id=account.id,
            )
        return self._account_read(account, sync)

    async def sync_mine(self, ctx: AuthContext) -> MeetingSyncResult:
        """Sync the caller's opted-in accounts now, when the organization allows."""
        organization = await meeting_repo.get_organization(self.db, ctx.organization_id)
        if organization is None or not organization.meetings_enabled:
            return MeetingSyncResult(synced_accounts=0, failed_accounts=0, meetings=0)
        syncs = [
            sync
            for sync in await meeting_repo.list_syncs(
                self.db, organization_id=ctx.organization_id, user_id=ctx.subject_id
            )
            if sync.is_enabled
        ]
        return await self._sync_syncs(syncs)

    async def sweep(self) -> MeetingSyncResult:
        """Sync every opted-in account in every organization with meetings on."""
        return await self._sync_syncs(await meeting_repo.list_enabled_syncs(self.db))

    async def _sync_syncs(self, syncs: list[MeetingSync]) -> MeetingSyncResult:
        synced = failed = meetings = 0
        for sync in syncs:
            account = await mcp_connection_repo.get_account(self.db, sync.connection_id)
            if account is None:
                failed += 1
                continue
            count = await self._sync_one(sync, account)
            if count is None:
                failed += 1
            else:
                synced += 1
                meetings += count
        return MeetingSyncResult(synced_accounts=synced, failed_accounts=failed, meetings=meetings)

    async def _sync_one(self, sync: MeetingSync, account: McpConnection) -> int | None:
        """Read one account's calendar and reconcile its meetings.

        One account's failure - a revoked grant, a provider outage - is
        recorded on its sync row and never stops the others: the work runs in
        a savepoint, so a failed read rolls back only itself. Returns how many
        meetings were seen, or `None` when the account could not be read.
        """
        try:
            async with self.db.begin_nested():
                count = await self._read_and_store(sync, account)
        except Exception as error:  # noqa: BLE001 - recorded on the sync row, sweep continues
            sync.consecutive_failures += 1
            sync.last_error = str(error)[:1000] or type(error).__name__
            await self.db.flush()
            logger.warning(
                "meeting sync failed for connection %s: %s", account.id, type(error).__name__
            )
            return None
        sync.consecutive_failures = 0
        sync.last_error = None
        sync.last_synced_at = datetime.now(UTC)
        await self.db.flush()
        return count

    async def _read_and_store(self, sync: MeetingSync, account: McpConnection) -> int:
        provider = _provider_of(account)
        if provider is None or not account.is_enabled:
            raise BadRequestError(message="This account has no calendar to sync")
        if not self._account_belongs(account, sync):
            raise BadRequestError(message="This account is not available here")
        if not _has_calendar_scope(account, provider):
            raise BadRequestError(
                message="Reconnect this account with calendar access to sync meetings"
            )
        from app.services.mcp_connection import McpConnectionService

        token = await McpConnectionService(self.db).integration_access_token(
            account, organization_id=sync.organization_id
        )
        if token is None:
            raise BadRequestError(message="Reconnect this account to sync meetings")
        now = datetime.now(UTC)
        end = now + timedelta(days=WINDOW_DAYS)
        if provider == "google_calendar":
            found = await fetch_google_meetings(
                token.get_secret_value(), start=now, end=end, include_solo=True
            )
        else:
            found = await fetch_outlook_meetings(
                token.get_secret_value(),
                start=now,
                end=end,
                account=(account.account_email or "").casefold(),
                subject=account.account_email if account.auth_type == "application" else None,
                include_solo=True,
            )
        await meeting_repo.upsert_meetings(
            self.db,
            [
                meeting_row(
                    meeting,
                    organization_id=sync.organization_id,
                    user_id=sync.user_id,
                    connection_id=account.id,
                    provider=provider,
                    seen_at=now,
                )
                for meeting in found
            ],
        )
        await meeting_repo.cancel_unseen(
            self.db,
            organization_id=sync.organization_id,
            user_id=sync.user_id,
            connection_id=account.id,
            start=now,
            end=end,
            seen_at=now,
        )
        await meeting_repo.prune_past(
            self.db,
            organization_id=sync.organization_id,
            user_id=sync.user_id,
            before=now - timedelta(days=PRUNE_AFTER_DAYS),
        )
        return len(found)

    def _account_belongs(self, account: McpConnection, sync: MeetingSync) -> bool:
        """The account is still the sync owner's, in the sync's organization.

        A personal account connected through another organization's app is not
        read here; one with no source organization is the person's own.
        """
        from app.services.mcp_connection import account_source_organization

        if account.scope == "org":
            return account.organization_id == sync.organization_id
        return account.user_id == sync.user_id and account_source_organization(account) in (
            None,
            sync.organization_id,
        )

    async def _calendar_accounts(self, ctx: AuthContext) -> list[McpConnection]:
        from app.services.mcp_connection import McpConnectionService

        accounts: list[McpConnection] = []
        for catalog_key in _PROVIDERS:
            accounts.extend(
                await McpConnectionService(self.db).list_accounts(
                    ctx, for_organization=False, provider=catalog_key
                )
            )
        return [account for account in accounts if account.is_enabled]

    async def _owned_calendar_account(
        self, ctx: AuthContext, connection_id: UUID
    ) -> McpConnection:
        """One of the caller's own calendar accounts, or the same 404 as absent."""
        account = await mcp_connection_repo.get_account(self.db, connection_id)
        if (
            account is None
            or account.scope != "user"
            or account.user_id != ctx.subject_id
            or _provider_of(account) is None
        ):
            raise NotFoundError(message="Connected account not found")
        from app.services.mcp_connection import account_source_organization

        if account_source_organization(account) not in (None, ctx.organization_id):
            raise NotFoundError(message="Connected account not found")
        return account

    @staticmethod
    def _account_read(
        account: McpConnection, sync: MeetingSync | None
    ) -> MeetingAccountRead:
        provider = _provider_of(account)
        assert provider is not None  # filtered by the callers above
        return MeetingAccountRead(
            connection_id=account.id,
            provider=provider,
            account_email=account.account_email,
            label=account.label,
            is_enabled=bool(sync and sync.is_enabled),
            last_synced_at=sync.last_synced_at if sync else None,
            last_error=sync.last_error if sync else None,
            consecutive_failures=sync.consecutive_failures if sync else 0,
        )
