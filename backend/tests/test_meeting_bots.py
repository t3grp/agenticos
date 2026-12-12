"""The meeting bot (#457, slice 3).

What is asserted is what a person or their organization would notice: no
bot without consent, the bot switch and a configured provider account; the
bot's name says it records; a webhook is believed only after its signature
holds; a redelivered recording webhook imports once; and join failures say
which failure they were.
"""

import base64
import hashlib
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.exceptions import BadRequestError, ConfigurationError
from app.core.permissions import AuthContext, OrgRoleName
from app.db.models.meeting import MeetingBot
from app.services import meeting_bots as bots
from app.services.meeting_bot_provider import (
    FakeProvider,
    parse_bot_event,
    sign_webhook,
    verify_webhook_signature,
)
from app.services.meeting_bots import MeetingBotService, bot_display_name, bot_notice

pytestmark = pytest.mark.anyio

ORG = uuid.uuid4()
USER = uuid.uuid4()
NOW = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
SECRET = "whsec_" + base64.b64encode(hashlib.sha256(b"test").digest()).decode()


def _ctx(role: str = OrgRoleName.MEMBER) -> AuthContext:
    return AuthContext(user_id=USER, organization_id=ORG, role=role)


def _organization(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "id": ORG,
        "meetings_enabled": True,
        "meeting_bot_enabled": True,
        "meeting_bot_provider": "fake",
        "meeting_bot_region": "us-east-1",
        "meeting_bot_name": "",
        "meeting_bot_api_key_secret_id": None,
        "meeting_bot_webhook_secret_id": None,
        "meeting_recording_retention_days": 30,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _meeting(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "id": uuid.uuid4(),
        "subject": "Kickoff",
        "status": "scheduled",
        "join_url": "https://meet.example.test/abc",
        "starts_at": NOW + timedelta(hours=1),
        "ends_at": NOW + timedelta(hours=2),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _bot(**overrides: object) -> MeetingBot:
    values: dict[str, object] = {
        "id": uuid.uuid4(),
        "organization_id": ORG,
        "user_id": USER,
        "meeting_id": uuid.uuid4(),
        "provider": "fake",
        "provider_bot_id": None,
        "provider_recording_id": None,
        "status": "scheduled",
        "title": "Kickoff",
        "bot_name": "AgenticOS Notetaker (recording)",
        "notice": "recording",
        "join_at": NOW,
        "consent_attested_by": USER,
        "consent_attested_at": NOW,
        "consent_version": "2026-12-13",
        "recording_id": None,
        "error_reason": None,
        "last_event_at": None,
        "created_by_api_key_id": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    return MeetingBot(**values)  # type: ignore[arg-type]


def _db() -> MagicMock:
    db = MagicMock()
    db.flush = AsyncMock()

    @asynccontextmanager
    async def nested():
        yield

    db.begin_nested = nested
    return db


class TestSignature:
    def test_signed_body_verifies_and_tampered_does_not(self) -> None:
        body = b'{"event":"recording.done"}'
        stamp = int(NOW.timestamp())
        signature = sign_webhook(SECRET, message_id="msg_1", timestamp=stamp, body=body)
        assert verify_webhook_signature(
            SECRET,
            message_id="msg_1",
            timestamp=str(stamp),
            signature=signature,
            body=body,
            now=NOW.timestamp(),
        )
        assert not verify_webhook_signature(
            SECRET,
            message_id="msg_1",
            timestamp=str(stamp),
            signature=signature,
            body=body + b" ",
            now=NOW.timestamp(),
        )

    def test_stale_timestamp_is_refused(self) -> None:
        body = b"{}"
        stamp = int(NOW.timestamp()) - 3600
        signature = sign_webhook(SECRET, message_id="msg_1", timestamp=stamp, body=body)
        assert not verify_webhook_signature(
            SECRET,
            message_id="msg_1",
            timestamp=str(stamp),
            signature=signature,
            body=body,
            now=NOW.timestamp(),
        )


class TestEvents:
    def test_recording_done_names_bot_and_recording(self) -> None:
        event = parse_bot_event(
            {
                "event": "recording.done",
                "data": {"bot": {"id": "b1"}, "recording": {"id": "r1"}},
            }
        )
        assert (event.kind, event.provider_bot_id, event.provider_recording_id) == (
            "recording_ready",
            "b1",
            "r1",
        )

    def test_waiting_room_timeout_is_its_own_failure(self) -> None:
        event = parse_bot_event(
            {
                "event": "bot.status_change",
                "data": {
                    "bot": {"id": "b1"},
                    "status": {"code": "waiting_room_timeout"},
                },
            }
        )
        assert event.kind == "waiting_room_timeout"

    def test_join_failure_and_unknown_event(self) -> None:
        failed = parse_bot_event(
            {
                "event": "bot.fatal",
                "data": {"bot": {"id": "b1"}, "status": {"code": "join_failed"}},
            }
        )
        assert failed.kind == "join_failed"
        assert parse_bot_event({"event": "bot.something", "data": {}}).kind == "ignored"


class TestNameAndNotice:
    def test_default_name_says_it_records(self) -> None:
        assert "recording" in bot_display_name(_organization())  # type: ignore[arg-type]

    def test_rename_without_recording_gains_the_suffix(self) -> None:
        name = bot_display_name(_organization(meeting_bot_name="Notes"))  # type: ignore[arg-type]
        assert name == "Notes (recording)"
        assert "consent" in bot_notice(name)


class TestFakeProvider:
    async def test_schedule_join_webhook_recording(self) -> None:
        from app.services.meeting_bot_provider import BotJoinRequest

        provider = FakeProvider()
        result = await provider.create_bot(
            BotJoinRequest(
                meeting_url="https://meet.example.test/abc",
                bot_name="Bot (recording)",
                notice="recording",
                join_at=NOW,
            )
        )
        body, headers = provider.webhook(secret=SECRET, provider_bot_id=result.provider_bot_id)
        assert verify_webhook_signature(
            SECRET,
            message_id=headers["svix-id"],
            timestamp=headers["svix-timestamp"],
            signature=headers["svix-signature"],
            body=body,
        )
        recording = await provider.fetch_recording(result.provider_bot_id)
        chunks = [chunk async for chunk in recording.chunks]
        assert b"".join(chunks).startswith(b"RIFF")


class TestOptIn:
    async def test_no_consent_no_bot(self) -> None:
        service = MeetingBotService(_db())
        with pytest.raises(BadRequestError):
            await service.opt_in(_ctx(), uuid.uuid4(), consent_attested=False)

    async def test_bot_switch_off_refuses(self) -> None:
        service = MeetingBotService(_db())
        with patch.object(
            bots.meeting_repo,
            "get_organization",
            AsyncMock(return_value=_organization(meeting_bot_enabled=False)),
        ), pytest.raises(BadRequestError):
            await service.opt_in(_ctx(), uuid.uuid4(), consent_attested=True)

    async def test_unconfigured_provider_refuses(self) -> None:
        service = MeetingBotService(_db())
        organization = _organization(
            meeting_bot_provider="recall", meeting_bot_api_key_secret_id=None
        )
        with patch.object(
            bots.meeting_repo, "get_organization", AsyncMock(return_value=organization)
        ), pytest.raises(ConfigurationError):
            await service.opt_in(_ctx(), uuid.uuid4(), consent_attested=True)

    async def test_opt_in_schedules_two_minutes_before(self) -> None:
        service = MeetingBotService(_db())
        meeting = _meeting()
        created: dict[str, object] = {}

        async def add_bot(db: object, bot: MeetingBot) -> MeetingBot:
            created["bot"] = bot
            return bot

        with (
            patch.object(
                bots.meeting_repo,
                "get_organization",
                AsyncMock(return_value=_organization()),
            ),
            patch.object(bots.settings, "MEETING_BOT_FAKE_ENABLED", True),
            patch.object(
                bots.MeetingRecordingService,
                "_resolved",
                AsyncMock(return_value=SimpleNamespace(provider="groq", model="turbo")),
            ),
            patch.object(
                bots.meeting_repo, "get_meeting", AsyncMock(return_value=meeting)
            ),
            patch.object(
                bots.meeting_repo, "get_bot_for_meeting", AsyncMock(return_value=None)
            ),
            patch.object(bots.meeting_repo, "add_bot", side_effect=add_bot),
            patch.object(
                bots.meeting_repo,
                "active_opt_out_hashes",
                AsyncMock(return_value=set()),
            ),
            patch.object(
                bots.meeting_repo,
                "add_consent_record",
                AsyncMock(side_effect=lambda _db, record: record),
            ),
            patch.object(bots, "record_audit", AsyncMock()),
        ):
            read = await service.opt_in(_ctx(), meeting.id, consent_attested=True)
        bot = created["bot"]
        assert isinstance(bot, MeetingBot)
        assert read.status == "scheduled"
        assert bot.join_at == meeting.starts_at - timedelta(minutes=2)
        assert "recording" in bot.bot_name


class TestWebhook:
    async def test_bad_signature_reads_nothing(self) -> None:
        organization = _organization(meeting_bot_webhook_secret_id=uuid.uuid4())

        @asynccontextmanager
        async def context():
            yield _db()

        with (
            patch.object(bots, "get_worker_db_context", context),
            patch.object(
                bots.meeting_repo,
                "get_organization",
                AsyncMock(return_value=organization),
            ),
            patch.object(
                bots.OrganizationSecretService,
                "api_key",
                AsyncMock(return_value=SECRET),
            ),
        ):
            accepted = await bots.handle_webhook(
                ORG,
                headers={
                    "svix-id": "msg_1",
                    "svix-timestamp": str(int(datetime.now(UTC).timestamp())),
                    "svix-signature": "v1,invalid",
                },
                body=b"{}",
            )
        assert accepted is False

    async def test_recording_ready_queues_import_once(self) -> None:
        organization = _organization(meeting_bot_webhook_secret_id=uuid.uuid4())
        bot = _bot(status="recording", provider_bot_id="fake-1")
        provider = FakeProvider()
        body, headers = provider.webhook(secret=SECRET, provider_bot_id="fake-1")
        enqueued = AsyncMock()

        @asynccontextmanager
        async def context():
            yield _db()

        async def update_bot(db: object, row: MeetingBot, **values: object) -> MeetingBot:
            for name, value in values.items():
                setattr(row, name, value)
            return row

        with (
            patch.object(bots, "get_worker_db_context", context),
            patch.object(
                bots.meeting_repo,
                "get_organization",
                AsyncMock(return_value=organization),
            ),
            patch.object(
                bots.OrganizationSecretService,
                "api_key",
                AsyncMock(return_value=SECRET),
            ),
            patch.object(
                bots.meeting_repo, "get_bot_by_provider_id", AsyncMock(return_value=bot)
            ),
            patch.object(bots.meeting_repo, "update_bot", side_effect=update_bot),
            patch.object(bots, "enqueue", enqueued),
        ):
            assert await bots.handle_webhook(ORG, headers=headers, body=body)
            # The same delivery again: already importing, nothing re-queued.
            assert await bots.handle_webhook(ORG, headers=headers, body=body)
        assert bot.status == "importing"
        assert enqueued.await_count == 1


class TestImport:
    async def test_existing_provider_recording_is_not_imported_twice(self) -> None:
        bot = _bot(
            status="importing",
            provider_bot_id="fake-1",
            provider_recording_id="fake-1-recording",
        )
        existing = SimpleNamespace(id=uuid.uuid4())

        @asynccontextmanager
        async def context():
            yield _db()

        async def update_bot(db: object, row: MeetingBot, **values: object) -> MeetingBot:
            for name, value in values.items():
                setattr(row, name, value)
            return row

        with (
            patch.object(bots, "get_worker_db_context", context),
            patch.object(bots.meeting_repo, "get_bot", AsyncMock(return_value=bot)),
            patch.object(
                bots.meeting_repo,
                "get_organization",
                AsyncMock(return_value=_organization()),
            ),
            patch.object(
                bots.meeting_repo,
                "get_recording_by_provider_id",
                AsyncMock(return_value=existing),
            ),
            patch.object(bots.meeting_repo, "update_bot", side_effect=update_bot),
        ):
            await bots.import_recording(bot.id, ORG)
        assert bot.status == "done"
        assert bot.recording_id == existing.id
