"""Consent, notice, retention and access for meetings (#457, slice 5).

What is asserted is what a participant or an organization would notice:
a notice cannot drop its disclosure, an opt-out stops the bot and
excludes the recording at every stage, retention deletes each part on
its own deadline and never under legal hold, a recording is readable
only by the people its visibility names, and a Minutes mapping that
cannot file is refused before it is saved.
"""

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.exceptions import BadRequestError, NotFoundError
from app.core.permissions import AuthContext, OrgRoleName
from app.db.models.meeting import MeetingBot, MeetingRecording
from app.schemas.meeting import MinutesMappingPreview
from app.services import meeting_bots as bots
from app.services import meeting_recordings as recordings
from app.services.meeting_bots import MeetingBotService, meeting_notices
from app.services.meeting_consent import (
    access_basis,
    mapping_errors,
    mapping_preview,
    opt_out_action,
    render_notice,
    retention_actions,
    template_errors,
)
from app.services.meeting_recordings import MeetingRecordingService

pytestmark = pytest.mark.anyio

ORG = uuid.uuid4()
USER = uuid.uuid4()
OTHER = uuid.uuid4()
NOW = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)


def _ctx(role: str = OrgRoleName.MEMBER, user: uuid.UUID = USER) -> AuthContext:
    return AuthContext(user_id=user, organization_id=ORG, role=role)


def _organization(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "id": ORG,
        "name": "Example Org",
        "meetings_enabled": True,
        "meeting_bot_enabled": True,
        "meeting_bot_provider": "fake",
        "meeting_bot_region": "us-east-1",
        "meeting_bot_name": "",
        "meeting_bot_api_key_secret_id": None,
        "meeting_bot_webhook_secret_id": None,
        "meeting_recording_retention_days": 30,
        "meeting_notice_chat_template": "",
        "meeting_notice_email_template": "",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _recording(**overrides: object) -> MeetingRecording:
    values: dict[str, object] = {
        "id": uuid.uuid4(),
        "organization_id": ORG,
        "user_id": USER,
        "meeting_id": uuid.uuid4(),
        "title": "Kickoff",
        "meeting_at": NOW,
        "filename": "kickoff.mp3",
        "mime_type": "audio/mpeg",
        "size_bytes": 1024,
        "duration_seconds": 60.0,
        "storage_path": "meeting-recordings/x/y.mp3",
        "sha256": "0" * 64,
        "status": "done",
        "consent_attested_by": USER,
        "consent_attested_at": NOW,
        "consent_version": "2026-12-13",
        "transcript": "[00:00] hello",
        "chunks_total": 1,
        "chunks_done": 1,
        "chunk_texts": [{"index": 0, "start_seconds": 0, "text": "hello"}],
        "provider": "openai",
        "model": "whisper-1",
        "diarized": False,
        "summary": {"summary": "Agreed.", "decisions": [], "actions": []},
        "minutes_table_id": None,
        "minutes_record_id": None,
        "minutes_error": None,
        "error_stage": None,
        "error_reason": None,
        "retention_delete_after": NOW,
        "audio_deleted_at": None,
        "visibility": "owner",
        "attendee_emails": ["ann@example.test"],
        "shared_user_ids": [],
        "legal_hold": False,
        "created_by_api_key_id": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    return MeetingRecording(**values)  # type: ignore[arg-type]


def _db() -> MagicMock:
    db = MagicMock()
    db.flush = AsyncMock()
    db.refresh = AsyncMock()

    @asynccontextmanager
    async def nested():
        yield

    db.begin_nested = nested
    return db


async def _update(_db: object, row: object, **values: object) -> object:
    for name, value in values.items():
        setattr(row, name, value)
    return row


class TestNoticeTemplates:
    def test_default_notices_disclose_recording_and_opt_out(self) -> None:
        _name, chat, email = meeting_notices(
            _organization(), meeting_title="Kickoff", starts_at=NOW, organizer="Ann"
        )
        assert "recording" in chat and "do not consent" in chat
        assert "Kickoff" in email and "opt-out" in email and "30 days" in email

    def test_custom_template_renders_placeholders(self) -> None:
        rendered = render_notice(
            "{bot_name} is recording {meeting_title} for {organization}.",
            channel="chat",
            bot_name="Notes (recording)",
            organization="Example Org",
            meeting_title="Kickoff",
            starts_at=NOW,
            organizer="Ann",
            retention_days=7,
        )
        assert rendered == "Notes (recording) is recording Kickoff for Example Org."

    def test_template_cannot_drop_disclosure_or_opt_out(self) -> None:
        assert template_errors("Hello everyone.", channel="chat")
        assert template_errors("We are recording.", channel="email")
        assert template_errors("{secret} is recording.", channel="chat")
        assert not template_errors(
            "Recording; leave to opt out.", channel="email"
        )


class TestOptOutStateMachine:
    def test_action_by_stage(self) -> None:
        assert opt_out_action(bot_status="scheduled", has_recording=False) == "cancel_bot"
        assert (
            opt_out_action(bot_status="recording", has_recording=False)
            == "leave_and_exclude"
        )
        assert (
            opt_out_action(bot_status="done", has_recording=True)
            == "exclude_recording"
        )
        assert opt_out_action(bot_status=None, has_recording=False) == "record_only"

    async def test_opt_out_in_meeting_leaves_and_excludes_recording(self) -> None:
        meeting = SimpleNamespace(
            id=uuid.uuid4(),
            user_id=OTHER,
            organizer="ann@example.test",
            attendees=["ann@example.test"],
            subject="Kickoff",
        )
        bot = MeetingBot(
            id=uuid.uuid4(),
            organization_id=ORG,
            user_id=OTHER,
            meeting_id=meeting.id,
            provider="fake",
            provider_bot_id="fake-1",
            status="recording",
            title="Kickoff",
            bot_name="Notes (recording)",
            notice="recording",
            join_at=NOW,
            consent_attested_by=OTHER,
            consent_attested_at=NOW,
            consent_version="2026-12-13",
        )
        recording = _recording(meeting_id=meeting.id, user_id=OTHER)
        provider = MagicMock()
        provider.cancel_bot = AsyncMock()
        storage = MagicMock()
        storage.delete = AsyncMock()
        consent: list[object] = []

        async def add_consent(_db: object, record: object) -> object:
            consent.append(record)
            return record

        with (
            patch.object(
                bots.meeting_repo,
                "get_meeting_in_org",
                AsyncMock(return_value=meeting),
            ),
            patch.object(
                bots.meeting_repo,
                "get_user_email",
                AsyncMock(return_value="ann@example.test"),
            ),
            patch.object(
                bots.meeting_repo,
                "get_bot_for_meeting_in_org",
                AsyncMock(return_value=bot),
            ),
            patch.object(
                bots.meeting_repo,
                "list_recordings_for_meeting",
                AsyncMock(return_value=[recording]),
            ),
            patch.object(bots.meeting_repo, "add_consent_record", side_effect=add_consent),
            patch.object(bots.meeting_repo, "update_bot", side_effect=_update),
            patch.object(
                bots.meeting_repo, "get_organization", AsyncMock(return_value=_organization())
            ),
            patch.object(bots, "_provider_for", AsyncMock(return_value=provider)),
            patch.object(recordings.meeting_repo, "update_recording", side_effect=_update),
            patch.object(recordings, "get_file_storage", return_value=storage),
            patch.object(bots, "record_audit", AsyncMock()) as audit,
        ):
            result = await MeetingBotService(_db()).opt_out(_ctx(), meeting.id)
        assert result.action == "leave_and_exclude"
        assert result.recording_excluded is True
        provider.cancel_bot.assert_awaited_once_with("fake-1")
        assert bot.status == "cancelled" and bot.opt_out_at is not None
        assert recording.status == "excluded"
        assert recording.transcript is None and recording.summary is None
        assert recording.storage_path is None
        # The consent record names the attendee by hash, never the address.
        assert consent[0].attendee_hash != "ann@example.test"  # type: ignore[attr-defined]
        audit.assert_awaited_once()

    async def test_non_attendee_cannot_opt_out(self) -> None:
        meeting = SimpleNamespace(
            id=uuid.uuid4(),
            user_id=OTHER,
            organizer="ann@example.test",
            attendees=["ann@example.test"],
            subject="Kickoff",
        )
        with (
            patch.object(
                bots.meeting_repo,
                "get_meeting_in_org",
                AsyncMock(return_value=meeting),
            ),
            patch.object(
                bots.meeting_repo,
                "get_user_email",
                AsyncMock(return_value="mallory@example.test"),
            ),
            pytest.raises(NotFoundError),
        ):
            await MeetingBotService(_db()).opt_out(_ctx(), meeting.id)


class TestAccess:
    def test_basis_by_visibility(self) -> None:
        common = {
            "owner_id": USER,
            "email": "ann@example.test",
            "attendee_emails": ["ann@example.test"],
            "shared_user_ids": [],
            "is_admin": False,
            "excluded": False,
        }
        assert access_basis(user_id=USER, visibility="owner", **common) == "owner"
        assert access_basis(user_id=OTHER, visibility="owner", **common) is None
        assert (
            access_basis(user_id=OTHER, visibility="attendees", **common) == "attendee"
        )
        assert access_basis(user_id=OTHER, visibility="org", **common) == "org"
        assert (
            access_basis(
                user_id=OTHER,
                visibility="owner",
                **{**common, "shared_user_ids": [str(OTHER)]},
            )
            == "shared"
        )
        assert (
            access_basis(
                user_id=USER, visibility="org", **{**common, "excluded": True}
            )
            is None
        )

    async def test_access_denied_is_not_found(self) -> None:
        recording = _recording(user_id=OTHER, visibility="owner")
        with (
            patch.object(
                recordings.meeting_repo,
                "get_recording",
                AsyncMock(return_value=recording),
            ),
            patch.object(
                recordings.meeting_repo,
                "get_user_email",
                AsyncMock(return_value="mallory@example.test"),
            ),
            pytest.raises(NotFoundError),
        ):
            await MeetingRecordingService(_db()).get_mine(_ctx(), recording.id)

    async def test_attendee_read_is_audited_with_basis(self) -> None:
        recording = _recording(user_id=OTHER, visibility="attendees")
        with (
            patch.object(
                recordings.meeting_repo,
                "get_recording",
                AsyncMock(return_value=recording),
            ),
            patch.object(
                recordings.meeting_repo,
                "get_user_email",
                AsyncMock(return_value="ann@example.test"),
            ),
            patch.object(recordings, "record_audit", AsyncMock()) as audit,
        ):
            detail = await MeetingRecordingService(_db()).get_mine(_ctx(), recording.id)
        assert detail.transcript == "[00:00] hello"
        assert audit.await_args.kwargs["details"] == {"basis": "attendee"}


class TestRetention:
    def test_actions_by_deadline_and_hold(self) -> None:
        common = {
            "now": NOW,
            "audio_delete_after": NOW - timedelta(days=1),
            "transcript_delete_after": NOW - timedelta(days=1),
            "minutes_delete_after": NOW + timedelta(days=1),
            "has_audio": True,
            "has_transcript": True,
            "has_minutes": True,
            "excluded": False,
        }
        assert retention_actions(legal_hold=False, **common) == (
            "audio",
            "transcript",
        )
        assert retention_actions(legal_hold=True, **common) == ()
        assert retention_actions(
            legal_hold=False, **{**common, "excluded": True}
        ) == ()

    async def test_sweep_deletes_each_part_and_skips_hold(self) -> None:
        due = _recording(
            retention_delete_after=NOW - timedelta(days=1),
            transcript_delete_after=NOW - timedelta(days=1),
            minutes_delete_after=NOW - timedelta(days=1),
        )
        held = _recording(
            legal_hold=True,
            retention_delete_after=NOW - timedelta(days=1),
            transcript_delete_after=NOW - timedelta(days=1),
            minutes_delete_after=NOW - timedelta(days=1),
        )
        storage = MagicMock()
        storage.delete = AsyncMock()

        @asynccontextmanager
        async def context():
            yield _db()

        with (
            patch.object(recordings, "get_worker_db_context", context),
            patch.object(
                recordings.meeting_repo,
                "list_retention_due",
                AsyncMock(return_value=[due, held]),
            ),
            patch.object(recordings.meeting_repo, "update_recording", side_effect=_update),
            patch.object(recordings, "get_file_storage", return_value=storage),
            patch.object(recordings, "record_audit", AsyncMock()),
        ):
            removed = await recordings.sweep_recording_retention()
        assert removed == 3
        assert due.storage_path is None
        assert due.transcript is None and due.chunk_texts == []
        assert due.summary is None
        assert held.transcript is not None and held.summary is not None


class TestMinutesMapping:
    def _columns(self) -> list[dict[str, object]]:
        return [
            {"id": str(uuid.uuid4()), "label": "Title", "type": "text", "archived": False},
            {"id": str(uuid.uuid4()), "label": "When", "type": "date", "archived": False},
            {"id": str(uuid.uuid4()), "label": "Body", "type": "long_text", "archived": False},
            {"id": str(uuid.uuid4()), "label": "Count", "type": "number", "archived": False},
            {"id": str(uuid.uuid4()), "label": "Old", "type": "long_text", "archived": True},
        ]

    def test_mapping_validation(self) -> None:
        columns = self._columns()
        good = {
            "title": str(columns[0]["id"]),
            "date": str(columns[1]["id"]),
            "transcript": str(columns[2]["id"]),
            "speakers": str(uuid.uuid4()),
        }
        errors = mapping_errors(good, columns)
        assert any("not on this table" in error for error in errors)
        assert mapping_errors(
            {"transcript": str(columns[3]["id"])}, columns
        )
        assert mapping_errors({"summary": str(columns[4]["id"])}, columns)
        duplicate = {
            "summary": str(columns[2]["id"]),
            "actions": str(columns[2]["id"]),
        }
        assert any("cannot hold both" in error for error in mapping_errors(duplicate, columns))
        valid = {"title": str(columns[0]["id"]), "transcript": str(columns[2]["id"])}
        assert mapping_errors(valid, columns) == []
        assert mapping_preview(valid)[str(columns[2]["id"])] == (
            "[00:00] Speaker 1: We agreed the plan."
        )

    async def test_preview_refuses_bad_mapping_with_errors(self) -> None:
        columns = self._columns()
        table = SimpleNamespace(
            name="Minutes",
            columns=[
                SimpleNamespace(
                    id=uuid.UUID(str(column["id"])),
                    label=column["label"],
                    type=column["type"],
                    archived=column["archived"],
                )
                for column in columns
            ],
        )
        service = MeetingRecordingService(_db())
        with patch.object(
            recordings.VirtualTableService,
            "describe_table",
            AsyncMock(return_value=table),
        ):
            preview = await service.preview_mapping(
                _ctx(),
                MinutesMappingPreview(
                    table_id=uuid.uuid4(),
                    minutes_columns={"transcript": str(columns[3]["id"])},
                ),
            )
        assert preview.errors and preview.cells == {}

    async def test_update_settings_refuses_bad_notice_role(self) -> None:
        # A mapping naming an unknown role never reaches the table.
        from app.schemas.meeting import RecordingSettingsUpdate

        service = MeetingRecordingService(_db())
        with (
            patch.object(
                recordings.meeting_repo,
                "get_organization",
                AsyncMock(return_value=_organization()),
            ),
            pytest.raises(BadRequestError),
        ):
            await service.update_settings(
                _ctx(OrgRoleName.ADMIN),
                RecordingSettingsUpdate(minutes_columns={"bogus": str(uuid.uuid4())}),
            )
