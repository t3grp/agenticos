"""Calendar meeting detection (#457, slice 1).

What is asserted is what a person or their organization would notice: nothing
syncs until the organization and the person both opt in, opting out deletes
what was detected, a re-read upserts the same occurrences instead of
duplicating them, a moved meeting cancels its old row, and the upcoming list
is soonest first and the caller's alone.
"""

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import SecretStr

from app.core.exceptions import BadRequestError, NotFoundError
from app.core.permissions import AuthContext, OrgRoleName
from app.db.models.meeting import Meeting
from app.services import meetings as meetings_service
from app.services.meetings import MeetingService, meeting_row
from app.services.portals import _calendar

pytestmark = pytest.mark.anyio

ORG = uuid.uuid4()
USER = uuid.uuid4()
OTHER = uuid.uuid4()
NOW = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)


def _ctx(user_id: uuid.UUID = USER) -> AuthContext:
    return AuthContext(user_id=user_id, organization_id=ORG, role=OrgRoleName.MEMBER)


def _account(**overrides: object) -> MagicMock:
    account = MagicMock(
        id=uuid.uuid4(),
        scope="user",
        user_id=USER,
        organization_id=None,
        catalog_key="google",
        account_email="ann@acme.test",
        label=None,
        is_enabled=True,
        auth_type="oauth",
        granted_scopes=["https://www.googleapis.com/auth/calendar.readonly"],
    )
    for key, value in overrides.items():
        setattr(account, key, value)
    return account


def _sync(account: MagicMock, *, enabled: bool = True) -> MagicMock:
    return MagicMock(
        id=uuid.uuid4(),
        organization_id=ORG,
        user_id=USER,
        connection_id=account.id,
        is_enabled=enabled,
        last_synced_at=None,
        last_error=None,
        consecutive_failures=0,
    )


def _detected(
    meeting_id: str = "uid-1", *, starts_at: datetime | None = None, join_url: str = ""
) -> _calendar.Meeting:
    start = starts_at or NOW + timedelta(hours=1)
    return _calendar.Meeting(
        meeting_id=meeting_id,
        subject="Kickoff",
        starts_at=start,
        ends_at=start + timedelta(minutes=30),
        organizer="ann@acme.test",
        attendees=("bob@client.test",),
        join_url=join_url,
        location="",
        description="",
        url="https://calendar.google.com/e1",
    )


def _db() -> MagicMock:
    db = MagicMock()
    db.flush = AsyncMock()

    @asynccontextmanager
    async def nested():
        yield

    db.begin_nested = nested
    return db


class TestMeetingRow:
    def test_join_provider_and_https_only(self) -> None:
        row = meeting_row(
            _detected(join_url="https://acme.zoom.us/j/1"),
            organization_id=ORG,
            user_id=USER,
            connection_id=uuid.uuid4(),
            provider="google_calendar",
            seen_at=NOW,
        )
        assert row["join_provider"] == "zoom"
        insecure = meeting_row(
            _detected(join_url="http://meet.google.com/abc"),
            organization_id=ORG,
            user_id=USER,
            connection_id=uuid.uuid4(),
            provider="google_calendar",
            seen_at=NOW,
        )
        assert insecure["join_url"] == ""
        assert insecure["join_provider"] is None

    def test_recurring_occurrences_and_a_move_are_distinct_keys(self) -> None:
        connection = uuid.uuid4()
        rows = [
            meeting_row(
                _detected(starts_at=NOW + timedelta(days=days)),
                organization_id=ORG,
                user_id=USER,
                connection_id=connection,
                provider="google_calendar",
                seen_at=NOW,
            )
            for days in (1, 8)
        ]
        keys = {(row["connection_id"], row["external_id"], row["starts_at"]) for row in rows}
        assert len(keys) == 2
        moved = meeting_row(
            _detected(starts_at=NOW + timedelta(days=1, hours=2)),
            organization_id=ORG,
            user_id=USER,
            connection_id=connection,
            provider="google_calendar",
            seen_at=NOW,
        )
        assert (moved["connection_id"], moved["external_id"], moved["starts_at"]) not in keys


class TestOptIn:
    async def test_opting_in_is_refused_while_the_organization_is_off(self) -> None:
        account = _account()
        service = MeetingService(_db())
        with (
            patch.object(
                meetings_service.mcp_connection_repo,
                "get_account",
                AsyncMock(return_value=account),
            ),
            patch(
                "app.services.mcp_connection.account_source_organization", return_value=None
            ),
            patch.object(
                meetings_service.meeting_repo,
                "get_organization",
                AsyncMock(return_value=SimpleNamespace(meetings_enabled=False)),
            ),
            pytest.raises(BadRequestError),
        ):
            await service.set_sync(_ctx(), account.id, is_enabled=True)

    async def test_another_persons_account_is_not_found(self) -> None:
        account = _account(user_id=OTHER)
        service = MeetingService(_db())
        with (
            patch.object(
                meetings_service.mcp_connection_repo,
                "get_account",
                AsyncMock(return_value=account),
            ),
            pytest.raises(NotFoundError),
        ):
            await service.set_sync(_ctx(), account.id, is_enabled=True)

    async def test_opting_out_deletes_detected_meetings(self) -> None:
        account = _account()
        sync = _sync(account, enabled=False)
        service = MeetingService(_db())
        delete = AsyncMock(return_value=3)
        with (
            patch.object(
                meetings_service.mcp_connection_repo,
                "get_account",
                AsyncMock(return_value=account),
            ),
            patch(
                "app.services.mcp_connection.account_source_organization", return_value=None
            ),
            patch.object(
                meetings_service.meeting_repo,
                "get_organization",
                AsyncMock(return_value=SimpleNamespace(meetings_enabled=True)),
            ),
            patch.object(
                meetings_service.meeting_repo, "upsert_sync", AsyncMock(return_value=sync)
            ),
            patch.object(meetings_service.meeting_repo, "delete_for_connection", delete),
        ):
            read = await service.set_sync(_ctx(), account.id, is_enabled=False)
        assert read.is_enabled is False
        delete.assert_awaited_once()

    async def test_sync_mine_is_a_no_op_while_the_organization_is_off(self) -> None:
        service = MeetingService(_db())
        with patch.object(
            meetings_service.meeting_repo,
            "get_organization",
            AsyncMock(return_value=SimpleNamespace(meetings_enabled=False)),
        ):
            result = await service.sync_mine(_ctx())
        assert result.synced_accounts == 0
        assert result.meetings == 0


class TestSync:
    async def _run_sync(self, found: list[_calendar.Meeting]) -> tuple[MagicMock, dict]:
        account = _account()
        sync = _sync(account)
        service = MeetingService(_db())
        captured: dict = {}

        async def upsert(_db: object, rows: list[dict]) -> None:
            captured["rows"] = rows

        token_service = MagicMock()
        token_service.integration_access_token = AsyncMock(return_value=SecretStr("token"))
        with (
            patch(
                "app.services.mcp_connection.account_source_organization", return_value=None
            ),
            patch(
                "app.services.mcp_connection.McpConnectionService",
                return_value=token_service,
            ),
            patch.object(
                meetings_service,
                "fetch_google_meetings",
                AsyncMock(return_value=found),
            ) as fetch,
            patch.object(meetings_service.meeting_repo, "upsert_meetings", upsert),
            patch.object(
                meetings_service.meeting_repo, "cancel_unseen", AsyncMock(return_value=0)
            ) as cancel,
            patch.object(
                meetings_service.meeting_repo, "prune_past", AsyncMock(return_value=0)
            ),
        ):
            count = await service._sync_one(sync, account)
        captured["count"] = count
        captured["fetch"] = fetch
        captured["cancel"] = cancel
        return sync, captured

    async def test_sync_upserts_the_window_and_cancels_unseen(self) -> None:
        sync, captured = await self._run_sync([_detected(), _detected("uid-2")])
        assert captured["count"] == 2
        assert [row["external_id"] for row in captured["rows"]] == ["uid-1", "uid-2"]
        assert sync.consecutive_failures == 0
        assert sync.last_error is None
        assert sync.last_synced_at is not None
        # The read is the shared portal reader, solo events kept.
        assert captured["fetch"].await_args.kwargs["include_solo"] is True
        captured["cancel"].assert_awaited_once()

    async def test_a_second_read_upserts_the_same_keys(self) -> None:
        _, first = await self._run_sync([_detected()])
        _, second = await self._run_sync([_detected()])
        key = lambda rows: {  # noqa: E731
            (row["external_id"], row["starts_at"]) for row in rows
        }
        assert key(first["rows"]) == key(second["rows"])

    async def test_a_mail_only_account_is_not_read(self) -> None:
        account = _account(granted_scopes=["https://www.googleapis.com/auth/gmail.readonly"])
        sync = _sync(account)
        service = MeetingService(_db())
        with patch(
            "app.services.mcp_connection.account_source_organization", return_value=None
        ):
            count = await service._sync_one(sync, account)
        assert count is None
        assert sync.consecutive_failures == 1
        assert "calendar access" in (sync.last_error or "")


class TestUpcoming:
    async def test_upcoming_is_the_callers_window_soonest_first(self) -> None:
        rows = [
            Meeting(
                id=uuid.uuid4(),
                organization_id=ORG,
                user_id=USER,
                connection_id=uuid.uuid4(),
                provider="google_calendar",
                external_id=f"uid-{index}",
                subject=f"Meeting {index}",
                starts_at=NOW + timedelta(hours=index),
                ends_at=None,
                organizer="",
                attendees=[],
                join_url="",
                join_provider=None,
                location="",
                description="",
                url="",
                status="scheduled",
                last_seen_at=NOW,
            )
            for index in (1, 2)
        ]
        service = MeetingService(_db())
        listing = AsyncMock(return_value=rows)
        with (
            patch.object(
                meetings_service.meeting_repo,
                "get_organization",
                AsyncMock(return_value=SimpleNamespace(meetings_enabled=True)),
            ),
            patch.object(meetings_service.meeting_repo, "list_upcoming", listing),
        ):
            items = await service.upcoming(_ctx())
        assert [item.external_id for item in items] == ["uid-1", "uid-2"]
        kwargs = listing.await_args.kwargs
        assert kwargs["organization_id"] == ORG
        assert kwargs["user_id"] == USER
        assert kwargs["end"] - kwargs["start"] == timedelta(days=14)
