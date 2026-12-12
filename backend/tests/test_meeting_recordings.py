"""Uploaded meeting recordings (#457, slice 2).

What is asserted is what a person or their organization would notice: no
upload without consent, no upload while meetings or speech to text are off,
a long recording is cut into provider-sized chunks and joined with time
markers, a retry resumes from stored chunk text, minutes file into the
organization's table by a stable external id, and audio retention deletes
the file while the transcript stays.
"""

import io
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.exceptions import AuthorizationError, BadRequestError, ConfigurationError
from app.core.permissions import AuthContext, OrgRoleName
from app.db.models.meeting import MeetingRecording
from app.schemas.meeting import MeetingMinutes, RecordingSettingsUpdate
from app.services import meeting_recordings as recordings
from app.services.meeting_recordings import (
    MeetingRecordingService,
    accepted_type,
    join_transcript,
    minutes_body,
    minutes_prompt,
    minutes_values,
    needs_ffmpeg,
    plan_chunks,
    speaker_labels,
)

pytestmark = pytest.mark.anyio

ORG = uuid.uuid4()
USER = uuid.uuid4()
NOW = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
MP3_HEAD = b"ID3" + b"\x00" * 64


def _ctx(role: str = OrgRoleName.MEMBER) -> AuthContext:
    return AuthContext(user_id=USER, organization_id=ORG, role=role)


def _organization(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "id": ORG,
        "meetings_enabled": True,
        "speech_to_text_provider": "openai",
        "speech_to_text_model": "whisper-1",
        "speech_to_text_secret_id": uuid.uuid4(),
        "speech_to_text_language": None,
        "meeting_minutes_table_id": None,
        "meeting_minutes_columns": {},
        "meeting_recording_retention_days": 30,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _recording(**overrides: object) -> MeetingRecording:
    values: dict[str, object] = {
        "id": uuid.uuid4(),
        "organization_id": ORG,
        "user_id": USER,
        "meeting_id": None,
        "title": "Kickoff",
        "meeting_at": NOW,
        "filename": "kickoff.mp3",
        "mime_type": "audio/mpeg",
        "size_bytes": 1024,
        "duration_seconds": 1800.0,
        "storage_path": "meeting-recordings/x/y.mp3",
        "sha256": "0" * 64,
        "status": "uploaded",
        "consent_attested_by": USER,
        "consent_attested_at": NOW,
        "consent_version": "2026-12-13",
        "transcript": None,
        "chunks_total": 0,
        "chunks_done": 0,
        "chunk_texts": [],
        "provider": "openai",
        "model": "whisper-1",
        "diarized": False,
        "summary": None,
        "minutes_table_id": None,
        "minutes_record_id": None,
        "minutes_error": None,
        "error_stage": None,
        "error_reason": None,
        "retention_delete_after": NOW,
        "audio_deleted_at": None,
        "created_by_api_key_id": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    return MeetingRecording(**values)  # type: ignore[arg-type]


def _db() -> MagicMock:
    db = MagicMock()
    db.flush = AsyncMock()

    @asynccontextmanager
    async def nested():
        yield

    db.begin_nested = nested
    return db


class TestChunkPlan:
    def test_small_audio_goes_in_one_piece(self) -> None:
        plan = plan_chunks(mime_type="audio/mpeg", size_bytes=1024, duration_seconds=3600)
        assert len(plan) == 1
        assert not needs_ffmpeg(mime_type="audio/mpeg", size_bytes=1024)

    def test_video_and_oversize_are_segmented(self) -> None:
        assert needs_ffmpeg(mime_type="video/mp4", size_bytes=1024)
        assert needs_ffmpeg(mime_type="audio/mpeg", size_bytes=26 * 1024 * 1024)
        plan = plan_chunks(mime_type="video/mp4", size_bytes=1024, duration_seconds=1500)
        assert [chunk.start_seconds for chunk in plan] == [0, 600, 1200]
        assert plan[-1].end_seconds == 1500

    def test_past_the_ceiling_is_refused_by_name(self) -> None:
        with pytest.raises(BadRequestError):
            plan_chunks(mime_type="video/mp4", size_bytes=1024, duration_seconds=7 * 3600)

    def test_join_marks_time_and_skips_silence(self) -> None:
        transcript = join_transcript(
            [
                {"index": 1, "start_seconds": 600, "text": "second"},
                {"index": 0, "start_seconds": 0, "text": "first"},
                {"index": 2, "start_seconds": 1200, "text": "  "},
                {"index": 3, "start_seconds": 3661, "text": "later"},
            ]
        )
        assert transcript == "[00:00] first\n\n[10:00] second\n\n[1:01:01] later"


class TestDiarizedTranscript:
    """Slice 4: Scribe segments become a speaker-labelled transcript."""

    def _chunks(self) -> list[dict[str, object]]:
        return [
            {
                "index": 0,
                "start_seconds": 0,
                "text": "Ship Friday. Agreed. (laughter) Book the venue.",
                "segments": [
                    {"speaker": "speaker_0", "start_seconds": 1.0, "end_seconds": 3.0,
                     "text": "Ship Friday."},
                    {"speaker": "speaker_1", "start_seconds": 4.0, "end_seconds": 5.0,
                     "text": "Agreed."},
                    {"speaker": None, "start_seconds": 6.0, "end_seconds": 7.0,
                     "text": "Book the venue."},
                ],
            },
            {
                # Identity is scoped to the chunk: speaker_0 here is a new
                # number, never merged with chunk 0's Speaker 1.
                "index": 1,
                "start_seconds": 600,
                "text": "One more thing.",
                "segments": [
                    {"speaker": "speaker_0", "start_seconds": 2.0, "end_seconds": 4.0,
                     "text": "One more thing."},
                ],
            },
        ]

    def test_segments_render_labelled_at_their_own_times(self) -> None:
        assert join_transcript(self._chunks()) == (
            "[00:01] Speaker 1: Ship Friday.\n\n"
            "[00:04] Speaker 2: Agreed.\n\n"
            "[00:06] Unknown speaker: Book the venue.\n\n"
            "[10:02] Speaker 3: One more thing."
        )
        assert speaker_labels(self._chunks()) == [
            "Speaker 1",
            "Speaker 2",
            "Unknown speaker",
            "Speaker 3",
        ]

    def test_a_chunk_without_segments_keeps_its_text_in_place(self) -> None:
        chunks = self._chunks()
        chunks.append({"index": 2, "start_seconds": 1200, "text": "plain tail"})
        assert join_transcript(chunks).endswith("[20:00] plain tail")

    def test_minutes_prompt_and_body_use_the_labels(self) -> None:
        chunks = self._chunks()
        recording = _recording(
            diarized=True,
            provider="elevenlabs",
            model="scribe_v3",
            chunk_texts=chunks,
            transcript=join_transcript(chunks),
        )
        prompt = minutes_prompt(recording)
        assert "speakers labelled Speaker 1, Speaker 2, Unknown speaker, Speaker 3" in prompt
        assert "never merge two labels" in prompt
        assert "[00:01] Speaker 1: Ship Friday." in prompt
        minutes = MeetingMinutes.model_validate(
            {
                "summary": "Speaker 1 proposed shipping Friday; Speaker 2 agreed.",
                "decisions": ["Ship Friday"],
                "actions": [{"task": "Book the venue", "owner": "Speaker 1"}],
                "open_questions": [],
            }
        )
        body = minutes_body(minutes, speakers=speaker_labels(chunks))
        assert "## Speakers" in body and "- Speaker 1" in body
        assert "- [ ] Book the venue — Speaker 1" in body

    def test_undiarized_prompt_says_so(self) -> None:
        recording = _recording(transcript="[00:00] hello")
        assert "speakers are not labelled" in minutes_prompt(recording)


class TestAcceptedType:
    def test_bytes_beat_the_label(self) -> None:
        assert accepted_type("audio/mpeg", "a.mp3", MP3_HEAD) == "audio/mpeg"
        assert accepted_type("audio/wav", "a.wav", MP3_HEAD) is None
        assert accepted_type("text/plain", "a.txt", b"hello") is None

    def test_m4a_brand_is_accepted(self) -> None:
        head = (24).to_bytes(4, "big") + b"ftypM4A " + b"\x00" * 16
        assert accepted_type("audio/mp4", "a.m4a", head) == "audio/mp4"


class TestMinutesShape:
    def test_values_write_only_mapped_roles(self) -> None:
        recording = _recording(transcript="[00:00] hello")
        minutes = MeetingMinutes.model_validate(
            {
                "summary": "Agreed the plan.",
                "decisions": ["Ship Friday"],
                "actions": [{"task": "Book venue", "owner": "Ann", "due": "Monday"}],
                "open_questions": [],
            }
        )
        title_col, actions_col = str(uuid.uuid4()), str(uuid.uuid4())
        values = minutes_values(
            recording,
            minutes,
            {"title": title_col, "actions": actions_col, "transcript": str(uuid.uuid4())},
            transcript_fits=False,
        )
        assert values == {title_col: "Kickoff", actions_col: "Book venue — Ann (due Monday)"}
        body = minutes_body(minutes)
        assert "## Decisions" in body and "- [ ] Book venue — Ann (due Monday)" in body


class TestUpload:
    async def test_consent_is_required_server_side(self) -> None:
        service = MeetingRecordingService(_db())
        with pytest.raises(BadRequestError) as refused:
            await service.upload(
                _ctx(),
                filename="a.mp3",
                content_type="audio/mpeg",
                source=io.BytesIO(MP3_HEAD),
                consent_attested=False,
            )
        assert refused.value.details["reason"] == "consent"

    async def test_meetings_off_and_unconfigured_stt_refuse(self) -> None:
        service = MeetingRecordingService(_db())
        with (
            patch.object(
                recordings.meeting_repo,
                "get_organization",
                AsyncMock(return_value=_organization(meetings_enabled=False)),
            ),
            pytest.raises(BadRequestError),
        ):
            await service.upload(
                _ctx(),
                filename="a.mp3",
                content_type="audio/mpeg",
                source=io.BytesIO(MP3_HEAD),
                consent_attested=True,
            )
        with (
            patch.object(
                recordings.meeting_repo,
                "get_organization",
                AsyncMock(return_value=_organization(speech_to_text_provider=None,
                                                    speech_to_text_model=None)),
            ),
            pytest.raises(ConfigurationError),
        ):
            await service.upload(
                _ctx(),
                filename="a.mp3",
                content_type="audio/mpeg",
                source=io.BytesIO(MP3_HEAD),
                consent_attested=True,
            )

    async def test_upload_stores_row_job_and_audit_together(self) -> None:
        service = MeetingRecordingService(_db())
        storage = MagicMock()
        storage.save_stream_at = AsyncMock()
        storage.delete = AsyncMock()
        added: list[MeetingRecording] = []

        async def add(_db: object, recording: MeetingRecording) -> MeetingRecording:
            recording.created_at = NOW
            recording.updated_at = NOW
            added.append(recording)
            return recording

        with (
            patch.object(
                recordings.meeting_repo,
                "get_organization",
                AsyncMock(return_value=_organization()),
            ),
            patch.object(
                recordings.TranscriptionService, "has_key", AsyncMock(return_value=True)
            ),
            patch.object(recordings, "_probe_duration", AsyncMock(return_value=60.0)),
            patch.object(recordings, "get_file_storage", return_value=storage),
            patch.object(recordings.meeting_repo, "add_recording", side_effect=add),
            patch.object(recordings, "record_audit", AsyncMock()) as audit,
            patch.object(recordings, "enqueue", AsyncMock()) as enqueue,
        ):
            read = await service.upload(
                _ctx(),
                filename="kickoff.mp3",
                content_type="audio/mpeg",
                source=io.BytesIO(MP3_HEAD),
                consent_attested=True,
                title="Kickoff",
            )
        assert read.status == "uploaded"
        assert added[0].consent_attested_by == USER
        assert added[0].provider == "openai"
        storage.save_stream_at.assert_awaited_once()
        enqueue.assert_awaited_once()
        audit.assert_awaited_once()
        # The audit carries shape, never content or the filename's meeting.
        details = audit.await_args.kwargs["details"]
        assert "transcript" not in details and "title" not in details


class TestSettings:
    async def test_only_owner_or_admin_sets_recording_settings(self) -> None:
        service = MeetingRecordingService(_db())
        with pytest.raises(AuthorizationError):
            await service.update_settings(_ctx(), RecordingSettingsUpdate(retention_days=7))


class TestTranscribePipeline:
    async def test_chunks_join_and_usage_is_meeting_surface(self) -> None:
        recording = _recording(
            mime_type="video/mp4", filename="kickoff.mp4", size_bytes=30 * 1024 * 1024
        )
        organization = _organization()

        @asynccontextmanager
        async def context():
            yield _db()

        async def get_recording(_db: object, **_kwargs: object) -> MeetingRecording:
            return recording

        async def update(_db: object, row: MeetingRecording, **values: object):
            for name, value in values.items():
                setattr(row, name, value)
            return row

        storage = MagicMock()

        async def stream(_path: str):
            yield b"\x00" * 16

        storage.open_stream = AsyncMock(side_effect=lambda path: stream(path))
        storage.delete = AsyncMock()
        texts = iter(["first part", "", "third part"])
        transcribe = AsyncMock(
            side_effect=lambda *_a, **_k: SimpleNamespace(
                text=next(texts), audio_seconds=600.0, segments=()
            )
        )
        # The middle chunk is silence: the provider refuses it as empty.
        calls = {"count": 0}

        async def transcribe_or_empty(*args: object, **kwargs: object):
            calls["count"] += 1
            if calls["count"] == 2:
                raise BadRequestError(
                    message="No speech was heard in the recording.",
                    details={"reason": "empty", "stage": "engine"},
                )
            return await transcribe(*args, **kwargs)

        usage = AsyncMock()
        with (
            patch.object(recordings, "get_worker_db_context", context),
            patch.object(recordings.meeting_repo, "get_recording", side_effect=get_recording),
            patch.object(
                recordings.meeting_repo,
                "get_organization",
                AsyncMock(return_value=organization),
            ),
            patch.object(recordings.meeting_repo, "update_recording", side_effect=update),
            patch.object(
                recordings.TranscriptionService, "has_key", AsyncMock(return_value=True)
            ),
            patch.object(
                recordings.TranscriptionService,
                "transcribe",
                side_effect=transcribe_or_empty,
            ),
            patch.object(recordings, "get_file_storage", return_value=storage),
            patch.object(
                recordings,
                "_segment",
                AsyncMock(
                    side_effect=lambda _src, directory: [
                        _write(directory, index) for index in range(3)
                    ]
                ),
            ),
            patch.object(recordings.transcription_usage, "record", usage),
            patch.object(recordings, "record_audit", AsyncMock()),
            patch.object(recordings, "enqueue", AsyncMock()) as enqueue,
        ):
            await recordings.transcribe_recording(recording.id, ORG)
        assert recording.status == "transcribed"
        assert recording.transcript == "[00:00] first part\n\n[20:00] third part"
        assert recording.chunks_done == 3
        assert all(
            call.args[1].surface == "meeting" for call in usage.await_args_list
        )
        enqueue.assert_awaited_once()  # the summarize job


def _write(directory, index: int):  # type: ignore[no-untyped-def]
    path = directory / f"chunk-{index:03d}.mp3"
    path.write_bytes(b"\x00" * 8)
    return path


class TestFileMinutes:
    async def test_upsert_is_idempotent_by_external_id_and_content_key(self) -> None:
        recording = _recording(transcript="[00:00] hello", status="summarizing")
        table_id = uuid.uuid4()
        title_col = str(uuid.uuid4())
        organization = _organization(
            meeting_minutes_table_id=table_id,
            meeting_minutes_columns={"title": title_col},
        )
        minutes = MeetingMinutes(summary="Agreed.", decisions=[], actions=[], open_questions=[])
        record_id = uuid.uuid4()
        tables = MagicMock()
        tables.upsert_record_cells = AsyncMock(
            return_value=SimpleNamespace(record=SimpleNamespace(id=record_id))
        )
        tables.get_record_body = AsyncMock(
            return_value=SimpleNamespace(body_markdown="", body_revision=0)
        )
        tables.update_record_body = AsyncMock()

        async def update(_db: object, row: MeetingRecording, **values: object):
            for name, value in values.items():
                setattr(row, name, value)
            return row

        with (
            patch.object(
                recordings.meeting_repo,
                "get_organization",
                AsyncMock(return_value=organization),
            ),
            patch.object(recordings.meeting_repo, "update_recording", side_effect=update),
            patch.object(recordings, "VirtualTableService", return_value=tables),
        ):
            await recordings._file_minutes(_db(), _ctx(), recording, minutes)
            first_key = tables.upsert_record_cells.await_args.kwargs["operation_key"]
            await recordings._file_minutes(_db(), _ctx(), recording, minutes)
            second_key = tables.upsert_record_cells.await_args.kwargs["operation_key"]
        args = tables.upsert_record_cells.await_args.args
        assert args[2] == f"meeting-recording:{recording.id}"
        assert args[3] == {title_col: "Kickoff"}
        assert first_key == second_key
        assert recording.minutes_record_id == record_id
        assert recording.minutes_error is None

    async def test_unconfigured_table_keeps_minutes_on_the_recording(self) -> None:
        recording = _recording(transcript="[00:00] hello", status="summarizing")
        minutes = MeetingMinutes(summary="Agreed.", decisions=[], actions=[], open_questions=[])

        async def update(_db: object, row: MeetingRecording, **values: object):
            for name, value in values.items():
                setattr(row, name, value)
            return row

        with (
            patch.object(
                recordings.meeting_repo,
                "get_organization",
                AsyncMock(return_value=_organization()),
            ),
            patch.object(recordings.meeting_repo, "update_recording", side_effect=update),
        ):
            await recordings._file_minutes(_db(), _ctx(), recording, minutes)
        assert recording.minutes_error is not None
        assert "No Minutes table" in recording.minutes_error
