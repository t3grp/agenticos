"""Uploaded meeting recordings: transcribe, summarize, file the minutes (#457).

Slice 2 of meetings. Slice 1 detects meetings on a calendar; this takes a
recording a person made themselves and uploads, with their attestation that
the participants consented. Nothing here joins or records a meeting.

The pipeline is two jobs. Transcription sends the audio to the organization's
speech-to-text pair in chunks the provider accepts (25 MiB at most): a file
that fits and is already a format the provider reads goes in one piece, and
anything else - a video export, a longer recording - is cut by ffmpeg into
ten-minute mono MP3 segments. Byte ranges are never sent: a slice of an MP3
is not audio a provider can read. Each chunk's text is stored as it lands,
so a retry resumes instead of paying twice. The transcript carries
`[mm:ss]` time markers; where the organization's pair diarizes - ElevenLabs Scribe, chosen per organization
over the recommended Groq Whisper Large v3 Turbo default ($0.04 per audio
hour, no labels) - each stretch of speech also carries its speaker
(`[mm:ss] Speaker 1: ...`), and the minutes are written against those
labels. Speaker identity is scoped to one transcription request, so a
chunked recording renumbers speakers per chunk rather than merging two
people under one label (`join_transcript`).

Summarizing runs the meeting-minutes system agent over the transcript and
keeps its answer on the recording whether or not the organization named a
Minutes table. When it did, the minutes are upserted there by external id,
so a retry updates one record instead of filing a second.

Audio is kept for the organization's retention (30 days by default, 0 for
"delete once transcribed"); the transcript and minutes stay.
"""

import asyncio
import hashlib
import logging
import math
import os
import shutil
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import BinaryIO
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.system_agents import MEETING_MINUTES
from app.core.audit import record_audit
from app.core.config import settings
from app.core.exceptions import (
    AppException,
    AuthenticationError,
    AuthorizationError,
    BadRequestError,
    ConfigurationError,
    ConflictError,
    NotFoundError,
)
from app.core.permissions import AuthContext, Perm, Scope
from app.db.models.meeting import CONSENT_VERSION, MeetingConsentRecord, MeetingRecording
from app.db.models.organization import Organization
from app.db.session import get_worker_db_context
from app.repositories import meeting_repo
from app.schemas.meeting import (
    LegalHoldUpdate,
    MeetingMinutes,
    MinutesColumnRead,
    MinutesMappingPreview,
    MinutesMappingPreviewRead,
    MinutesTableColumns,
    MinutesTableList,
    MinutesTableRead,
    OptOutRead,
    RecordingDetail,
    RecordingRead,
    RecordingSettingsRead,
    RecordingSettingsUpdate,
    RecordingSharingUpdate,
)
from app.schemas.virtual_table import RecordBodyUpdate
from app.services import speech_to_text, speech_to_text_settings, transcription_usage
from app.services.meeting_consent import (
    MINUTES_ROLES,
    SAMPLE_MINUTES,
    VISIBILITIES,
    access_basis,
    attendee_hash,
    mapping_errors,
    mapping_preview,
    normalize_email,
    retention_actions,
)
from app.services.api_key import job_context
from app.services.background_jobs import enqueue
from app.services.file_storage import get_file_storage
from app.services.media_types import sniff_av_header
from app.services.speech_to_text_settings import ResolvedSpeechToText
from app.services.system_agent_runner import SystemAgentRunner
from app.services.transcription import MAX_BYTES as STT_MAX_BYTES
from app.services.transcription import (
    RECORDING_EXTENSIONS,
    Recording,
    TranscriptionService,
    recording_type,
)
from app.services.virtual_tables.facade import VirtualTableService
from app.worker.jobs import (
    SUMMARIZE_MEETING_RECORDING,
    TRANSCRIBE_MEETING_RECORDING,
    MeetingRecordingJob,
)

logger = logging.getLogger(__name__)

CHUNK_SECONDS = 600
"""One transcription chunk: ten minutes, re-encoded at 48 kbps mono, is under
4 MiB - far inside the provider's 25 MiB, and short enough that one failed
chunk is cheap to redo."""

MAX_CHUNKS = 36
"""Six hours of meeting. Past that the recording is refused by name rather
than transcribed for a day."""

CHUNK_TIMEOUT_SECONDS = 900.0
"""How long one meeting chunk may take at the provider. The voice-note
bound (60 s) is for a person waiting in a chat window; a ten-minute
diarized chunk, or a single-shot file just under 25 MiB, is a job."""

MAX_TRANSCRIPT_CHARS = 200_000
"""What the minutes agent is handed. A longer transcript is cut with a note
in the prompt; the full text stays on the recording."""

CONSENT_REQUIRED = (
    "Confirm that everyone recorded consented to the recording and its transcription."
)
NOT_CONFIGURED = (
    "Speech to text is not set up for this organization. An Owner or Admin "
    "chooses a provider, model and key in the organization's settings."
)
MEETINGS_OFF = "Meetings are off for this organization."
NO_FFMPEG = (
    "This recording needs ffmpeg to prepare it for transcription, and this "
    "deployment does not have it. Upload audio under 25 MiB instead."
)
AUDIO_GONE = "The recording's audio has been deleted, so it cannot be transcribed again."
MINUTES_UNCONFIGURED = (
    "No Minutes table is set for this organization, so the minutes were kept "
    "on the recording only. An Owner or Admin can set one under Meetings."
)
REQUESTER_GONE = "Whoever uploaded this recording is no longer a member."

# What may be uploaded, by the type the bytes declare. Video goes through
# ffmpeg for its audio track; `audio/flac` likewise, as no provider pair here
# is sent FLAC. Extensions are the fallback when a client sends no type.
ACCEPTED_TYPES: dict[str, str] = {
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/mp4": "m4a",
    "audio/ogg": "ogg",
    "audio/webm": "webm",
    "audio/flac": "flac",
    "video/mp4": "mp4",
    "video/webm": "webm",
    "video/quicktime": "mov",
}
_EXTENSION_TYPES = {extension: mime for mime, extension in ACCEPTED_TYPES.items()}
_EXTENSION_TYPES["mp4"] = "video/mp4"

# MINUTES_ROLES lives in meeting_consent with the mapping rules; slice 5
# adds `attendees` and `speakers` to the roles slice 2 mapped.


@dataclass(frozen=True)
class ChunkPlan:
    """One piece of a recording to transcribe, in seconds from its start."""

    index: int
    start_seconds: float
    end_seconds: float | None
    """`None` for the single-shot plan and the last segment of an unmeasured file."""


def needs_ffmpeg(*, mime_type: str, size_bytes: int) -> bool:
    """Whether this file must be cut or converted before a provider reads it."""
    return size_bytes > STT_MAX_BYTES or mime_type not in RECORDING_EXTENSIONS


def plan_chunks(
    *, mime_type: str, size_bytes: int, duration_seconds: float | None
) -> list[ChunkPlan]:
    """How a recording is divided for transcription.

    One piece when it fits the provider and is a format it reads; otherwise
    ten-minute segments, counted from the duration when it is known. An
    unmeasured file plans one segment and the segmenter discovers the rest.

    Raises:
        BadRequestError: The recording runs past `MAX_CHUNKS` chunks.
    """
    if not needs_ffmpeg(mime_type=mime_type, size_bytes=size_bytes):
        return [ChunkPlan(index=0, start_seconds=0.0, end_seconds=duration_seconds)]
    if duration_seconds is None or duration_seconds <= 0:
        return [ChunkPlan(index=0, start_seconds=0.0, end_seconds=None)]
    count = math.ceil(duration_seconds / CHUNK_SECONDS)
    if count > MAX_CHUNKS:
        raise BadRequestError(
            message=f"The recording is longer than {MAX_CHUNKS * CHUNK_SECONDS // 3600} hours.",
            details={"reason": "too_long"},
        )
    return [
        ChunkPlan(
            index=index,
            start_seconds=index * CHUNK_SECONDS,
            end_seconds=min((index + 1) * CHUNK_SECONDS, duration_seconds),
        )
        for index in range(count)
    ]


def marker(seconds: float) -> str:
    """A chunk's start as `[mm:ss]`, or `[h:mm:ss]` past the hour."""
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"[{hours}:{minutes:02d}:{secs:02d}]"
    return f"[{minutes:02d}:{secs:02d}]"


UNKNOWN_SPEAKER = "Unknown speaker"
"""Speech the provider heard but could not attribute. Named, never folded
into whoever spoke last and never numbered as if it were a person."""


def _chunk_segments(chunk: dict[str, object]) -> list[dict[str, object]]:
    segments = chunk.get("segments")
    if not isinstance(segments, list):
        return []
    return [segment for segment in segments if isinstance(segment, dict)]


def _labelled_lines(
    chunk_texts: list[dict[str, object]],
) -> list[tuple[int, str, float, str]]:
    """(chunk index, speaker label, start seconds, text) per segment, in order.

    Speakers are numbered by first appearance as `Speaker 1`, `Speaker 2`,
    ... - but identity is scoped to the chunk that produced it. A provider
    diarizes one request at a time: `speaker_0` in chunk 2 is not promised
    to be `speaker_0` in chunk 1, and a single-shot recording (one request)
    is the only one whose labels are exact throughout. Numbering therefore
    restarts its mapping per chunk and continues the count, so two people
    are never merged under one label; the cost is that one person speaking
    in two chunks carries two numbers, which the minutes prompt is told.
    Unattributed speech is `Unknown speaker` in every chunk.
    """
    lines: list[tuple[int, str, float, str]] = []
    numbered = 0
    for chunk in sorted(chunk_texts, key=lambda item: int(str(item["index"]))):
        offset = float(str(chunk.get("start_seconds") or 0))
        labels: dict[str, str] = {}
        for segment in _chunk_segments(chunk):
            text = str(segment.get("text") or "").strip()
            if not text:
                continue
            raw = segment.get("speaker")
            speaker = raw.strip() if isinstance(raw, str) and raw.strip() else None
            if speaker is None:
                label = UNKNOWN_SPEAKER
            elif speaker in labels:
                label = labels[speaker]
            else:
                numbered += 1
                label = labels[speaker] = f"Speaker {numbered}"
            start = segment.get("start_seconds")
            at = offset + (
                float(start)
                if isinstance(start, int | float) and not isinstance(start, bool)
                else 0.0
            )
            lines.append((int(str(chunk["index"])), label, at, text))
    return lines


def speaker_labels(chunk_texts: list[dict[str, object]]) -> list[str]:
    """The speaker labels a diarized transcript uses, in first-appearance order."""
    labels: list[str] = []
    for _index, label, _at, _text in _labelled_lines(chunk_texts):
        if label not in labels:
            labels.append(label)
    return labels


def join_transcript(chunk_texts: list[dict[str, object]]) -> str:
    """The chunks as one transcript, each under its time marker.

    A diarized chunk renders one line per speaker segment -
    `[mm:ss] Speaker 1: ...` at the segment's own time - instead of one
    block under the chunk's marker. A chunk without segments (an
    undiarized pair, a provider answer with no words to label, or a chunk
    kept from before the pair changed) renders as before, in place, so a
    mixed recording loses no speech. Empty chunks (silence the engine
    heard nothing in) leave no marker: a timestamp with nothing after it
    reads as a gap in the record.
    """
    labelled: dict[int, list[str]] = {}
    for index, label, at, text in _labelled_lines(chunk_texts):
        labelled.setdefault(index, []).append(f"{marker(at)} {label}: {text}")
    parts = []
    for chunk in sorted(chunk_texts, key=lambda item: int(str(item["index"]))):
        index = int(str(chunk["index"]))
        if index in labelled:
            parts.extend(labelled[index])
            continue
        text = str(chunk.get("text") or "").strip()
        if text:
            parts.append(f"{marker(float(str(chunk['start_seconds'])))} {text}")
    return "\n\n".join(parts)


def accepted_type(content_type: str | None, filename: str, head: bytes) -> str | None:
    """The recording type these bytes are, or `None` when it is not accepted.

    The bytes decide where they can: a container signature beats a client's
    label. M4A and MOV share the MP4 box the sniffer reads as `video/mp4`, so
    their brands are checked here; an audio-only MP4 sent as `audio/mp4` is
    taken at its word, as the provider reads the same container either way.
    """
    declared = recording_type(content_type or "")
    if declared not in ACCEPTED_TYPES:
        declared = _EXTENSION_TYPES.get(_extension(filename), "")
    if declared not in ACCEPTED_TYPES:
        return None
    sniffed = sniff_av_header(head)
    if sniffed is not None and sniffed != declared:
        # The MP4 family and WebM each carry audio and video under one
        # signature; within the family the declared type stands.
        family = {"video/mp4", "audio/mp4", "video/quicktime"}
        webm = {"video/webm", "audio/webm"}
        if not ({sniffed, declared} <= family or {sniffed, declared} <= webm):
            return None
    if sniffed is None and declared not in {"audio/mp4", "video/quicktime", "audio/webm"}:
        # No signature where one is expected: not the container it claims.
        # M4A/MOV brands and headerless WebM audio are the exceptions ffmpeg
        # and the provider settle between them.
        if not _mp4_family_brand(head):
            return None
    return declared


def _extension(filename: str) -> str:
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def _mp4_family_brand(head: bytes) -> bool:
    return len(head) >= 12 and head[4:8] == b"ftyp"


def minutes_body(
    minutes: MeetingMinutes,
    *,
    transcript_note: str | None = None,
    speakers: list[str] | None = None,
) -> str:
    """The minutes as the record page's Markdown body.

    `speakers` names the labels the transcript uses, so the record says
    who the minutes attribute speech to without opening the transcript.
    Labels only - a name is the organization's to add, never guessed here.
    """
    lines = ["## Summary", "", minutes.summary.strip()]
    if speakers:
        lines += ["", "## Speakers", ""]
        lines += [f"- {speaker}" for speaker in speakers]
    if minutes.decisions:
        lines += ["", "## Decisions", ""]
        lines += [f"- {decision}" for decision in minutes.decisions]
    if minutes.actions:
        lines += ["", "## Actions", ""]
        for action in minutes.actions:
            suffix = ""
            if action.owner:
                suffix += f" — {action.owner}"
            if action.due:
                suffix += f" (due {action.due})"
            lines.append(f"- [ ] {action.task}{suffix}")
    if minutes.open_questions:
        lines += ["", "## Open questions", ""]
        lines += [f"- {question}" for question in minutes.open_questions]
    if transcript_note:
        lines += ["", transcript_note]
    return "\n".join(lines)[:100_000]


def minutes_values(
    recording: MeetingRecording,
    minutes: MeetingMinutes,
    mapping: dict[str, str],
    *,
    transcript_fits: bool,
) -> dict[str, str]:
    """The mapped Minutes cells for this recording, by column id.

    Only mapped roles are written. The transcript cell is written only when
    the whole transcript fits a record; a cut transcript in a cell would read
    as the whole meeting, so the body notes where the full text lives instead.
    """
    by_role: dict[str, str] = {
        "title": recording.title or recording.filename,
        "attendees": ", ".join(getattr(recording, "attendee_emails", []) or []),
        "speakers": ", ".join(speaker_labels(recording.chunk_texts or [])),
        "summary": minutes.summary,
        "actions": "\n".join(
            action.task
            + (f" — {action.owner}" if action.owner else "")
            + (f" (due {action.due})" if action.due else "")
            for action in minutes.actions
        ),
    }
    when = recording.meeting_at or recording.created_at
    if when is not None:
        by_role["date"] = when.date().isoformat()
    if transcript_fits and recording.transcript:
        by_role["transcript"] = recording.transcript
    return {
        mapping[role]: value for role, value in by_role.items() if role in mapping and value
    }


def minutes_prompt(recording: MeetingRecording) -> str:
    """What the minutes agent is handed for one transcribed recording.

    A diarized transcript is introduced as labelled, with the chunking
    caveat stated where it applies: labels are exact within one
    transcription request, and a chunked recording may number one person
    twice, so the agent attributes by label and never merges labels or
    invents names for them. An undiarized transcript says speakers are
    not labelled, as before.
    """
    transcript = recording.transcript or ""
    note = ""
    if len(transcript) > MAX_TRANSCRIPT_CHARS:
        transcript = transcript[:MAX_TRANSCRIPT_CHARS]
        note = (
            "\n\n(The transcript was cut here for length; write minutes "
            "for what is above and say they cover part of the meeting.)"
        )
    when = recording.meeting_at or recording.created_at
    if recording.diarized:
        labels = speaker_labels(recording.chunk_texts)
        heading = (
            "Transcript (speakers labelled "
            + (", ".join(labels) if labels else "Speaker 1, Speaker 2, ...")
            + "; [mm:ss] marks time). Attribute decisions and actions to "
            "the speaker label that stated them, as the action's owner "
            "where the transcript gives no name. Labels are numbers, not "
            "names: never invent a name for one, and never merge two "
            "labels into one person - a long recording is transcribed in "
            "parts, so one person may carry two numbers. Speech marked "
            f"{UNKNOWN_SPEAKER} is unattributed; do not assign it."
        )
    else:
        heading = "Transcript (speakers are not labelled; [mm:ss] marks time):"
    return (
        f"Meeting: {recording.title or recording.filename}\n"
        f"Date: {when.date().isoformat() if when else 'unknown'}\n\n"
        f"{heading}\n\n{transcript}{note}"
    )


async def _probe_duration(path: Path) -> float | None:
    """The file's length by ffprobe, or `None` where it cannot say.

    Bounded like the media inspector's probe: file protocol and the accepted
    containers only, no diagnostics out. A missing ffprobe is not a refusal -
    the segmenter and the provider still settle the file between them.
    """
    binary = shutil.which("ffprobe")
    if binary is None:
        return None
    command = [
        binary,
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        "mp3,wav,ogg,matroska,mov,flac",
        "-show_entries",
        "format=duration",
        "-of",
        "csv=p=0",
        "-i",
        str(path),
    ]
    try:
        async with asyncio.timeout(15):
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            output, _ = await process.communicate()
    except (OSError, TimeoutError):
        return None
    try:
        duration = float(output.decode().strip())
    except ValueError:
        return None
    return duration if math.isfinite(duration) and duration > 0 else None


def _read(recording: MeetingRecording) -> RecordingRead:
    return RecordingRead.model_validate(recording)


class MeetingRecordingService:
    """Uploads, reads and settings for one organization's recordings."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def _organization(self, ctx: AuthContext) -> Organization:
        organization = await meeting_repo.get_organization(self.db, ctx.organization_id)
        if organization is None:
            raise NotFoundError(message="Organization not found")
        return organization

    async def _resolved(
        self, organization: Organization
    ) -> ResolvedSpeechToText | None:
        """The organization's speech-to-text pair, with a usable key, or None."""
        resolved = speech_to_text_settings.resolve(organization=organization, agent=None)
        if resolved is None:
            return None
        if not await TranscriptionService(self.db).has_key(
            organization.id,
            provider=resolved.provider,
            secret_id=resolved.secret_id,
            shared_key=resolved.shared_key,
        ):
            return None
        return resolved

    async def settings(self, ctx: AuthContext) -> RecordingSettingsRead:
        organization = await self._organization(ctx)
        resolved = await self._resolved(organization)
        return RecordingSettingsRead(
            meetings_enabled=organization.meetings_enabled,
            minutes_table_id=organization.meeting_minutes_table_id,
            minutes_columns=dict(organization.meeting_minutes_columns or {}),
            retention_days=organization.meeting_recording_retention_days,
            transcript_retention_days=getattr(
                organization, "meeting_transcript_retention_days", None
            ),
            minutes_retention_days=getattr(
                organization, "meeting_minutes_retention_days", None
            ),
            default_visibility=getattr(
                organization, "meeting_recording_visibility", "owner"
            ),
            max_upload_mb=settings.MEETING_MAX_UPLOAD_SIZE_MB,
            transcription_configured=resolved is not None,
            transcription_provider=resolved.provider if resolved else None,
            transcription_model=resolved.model if resolved else None,
            transcription_diarization=bool(
                resolved and speech_to_text.diarizes(resolved.provider, resolved.model)
            ),
        )

    async def _table_columns(
        self, ctx: AuthContext, table_id: UUID
    ) -> tuple[str, list[dict[str, object]]]:
        """One Minutes table's live columns, or a refusal naming the table."""
        try:
            table = await VirtualTableService(self.db).describe_table(ctx, table_id)
        except (NotFoundError, AuthorizationError):
            raise BadRequestError(
                message="That Minutes table is not in this organization.",
                details={"reason": "unknown_table"},
            ) from None
        return table.name, [
            {
                "id": str(column.id),
                "label": column.label,
                "type": column.type,
                "archived": column.archived,
            }
            for column in table.columns
        ]

    async def minutes_tables(self, ctx: AuthContext) -> MinutesTableList:
        """Tables the caller may map minutes into, for the mapping editor."""
        tables = await VirtualTableService(self.db).list_tables(ctx, limit=100)
        items = [
            MinutesTableRead(id=table.id, name=table.name) for table in tables.items
        ]
        return MinutesTableList(items=items, total=len(items))

    async def minutes_table_columns(
        self, ctx: AuthContext, table_id: UUID
    ) -> MinutesTableColumns:
        name, columns = await self._table_columns(ctx, table_id)
        return MinutesTableColumns(
            table_id=table_id,
            name=name,
            columns=[
                MinutesColumnRead(
                    id=UUID(str(column["id"])),
                    label=str(column["label"]),
                    type=str(column["type"]),
                    archived=bool(column["archived"]),
                )
                for column in columns
            ],
        )

    async def preview_mapping(
        self, ctx: AuthContext, data: MinutesMappingPreview
    ) -> MinutesMappingPreviewRead:
        """Check a proposed mapping and show the synthetic record it files."""
        _name, columns = await self._table_columns(ctx, data.table_id)
        mapping = {
            role: column for role, column in data.minutes_columns.items() if column
        }
        errors = mapping_errors(mapping, columns)
        minutes = MeetingMinutes(
            summary=SAMPLE_MINUTES["summary"],
            decisions=["Ship Friday"],
            actions=[],
            open_questions=[],
        )
        return MinutesMappingPreviewRead(
            errors=errors,
            cells={} if errors else mapping_preview(mapping),
            body=minutes_body(minutes, speakers=["Speaker 1", "Speaker 2"]),
        )

    async def update_settings(
        self, ctx: AuthContext, data: RecordingSettingsUpdate
    ) -> RecordingSettingsRead:
        """Set where minutes land and how long each part is kept.

        Owner/Admin only. A mapping is validated against the table's
        live columns - role, type, archived, one column per role - so a
        mapping that cannot file is refused here, not at minutes time.
        """
        if ctx.permissions.get(Perm.ORG_SETTINGS, Scope.NONE) is Scope.NONE:
            raise AuthorizationError(
                message="Only an Owner or Admin can change meeting recording settings."
            )
        organization = await self._organization(ctx)
        table_id = organization.meeting_minutes_table_id
        columns = dict(organization.meeting_minutes_columns or {})
        retention = organization.meeting_recording_retention_days
        transcript_retention = getattr(
            organization, "meeting_transcript_retention_days", None
        )
        minutes_retention = getattr(organization, "meeting_minutes_retention_days", None)
        visibility = getattr(organization, "meeting_recording_visibility", "owner")
        if "minutes_table_id" in data.model_fields_set:
            table_id = data.minutes_table_id
        if data.minutes_columns is not None:
            columns = {
                role: column
                for role, column in data.minutes_columns.items()
                if role in MINUTES_ROLES and column
            }
            unknown = sorted(set(data.minutes_columns) - set(MINUTES_ROLES))
            if unknown:
                raise BadRequestError(
                    message=f"Unknown Minutes role: {unknown[0]}.",
                    details={"reason": "invalid_mapping"},
                )
            for column in columns.values():
                try:
                    UUID(column)
                except ValueError:
                    raise BadRequestError(
                        message="A Minutes column mapping must name column ids.",
                        details={"reason": "invalid_mapping"},
                    ) from None
        if data.retention_days is not None:
            if not 0 <= data.retention_days <= 3650:
                raise BadRequestError(
                    message="Retention is between 0 and 3650 days.",
                    details={"reason": "invalid_retention"},
                )
            retention = data.retention_days
        for field, current in (
            ("transcript_retention_days", transcript_retention),
            ("minutes_retention_days", minutes_retention),
        ):
            if field in data.model_fields_set:
                value = getattr(data, field)
                if value is not None and not 1 <= value <= 3650:
                    raise BadRequestError(
                        message="Transcript and minutes retention is 1 to 3650 days, "
                        "or empty to keep them.",
                        details={"reason": "invalid_retention"},
                    )
                if field == "transcript_retention_days":
                    transcript_retention = value
                else:
                    minutes_retention = value
        if data.default_visibility is not None:
            if data.default_visibility not in VISIBILITIES:
                raise BadRequestError(
                    message="Visibility is owner, attendees or org.",
                    details={"reason": "invalid_visibility"},
                )
            visibility = data.default_visibility
        if table_id is not None:
            # The table must be one this caller can see in this organization;
            # naming another organization's table files minutes nowhere.
            _name, table_columns = await self._table_columns(ctx, table_id)
            errors = mapping_errors(columns, table_columns)
            if errors:
                raise BadRequestError(
                    message=errors[0], details={"reason": "invalid_mapping"}
                )
        await meeting_repo.set_recording_settings(
            self.db,
            organization,
            minutes_table_id=table_id,
            minutes_columns=columns,
            retention_days=retention,
            transcript_retention_days=transcript_retention,
            minutes_retention_days=minutes_retention,
            default_visibility=visibility,
        )
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action="meeting.recording_settings_updated",
            target_type="organization",
            target_id=str(ctx.organization_id),
            details={
                "minutes_table_set": table_id is not None,
                "mapped_roles": sorted(columns),
                "retention_days": retention,
                "transcript_retention_days": transcript_retention,
                "minutes_retention_days": minutes_retention,
                "default_visibility": visibility,
            },
        )
        return await self.settings(ctx)

    async def upload(
        self,
        ctx: AuthContext,
        *,
        filename: str,
        content_type: str | None,
        source: BinaryIO,
        consent_attested: bool,
        title: str = "",
        meeting_id: UUID | None = None,
        meeting_at: datetime | None = None,
    ) -> RecordingRead:
        """Store one recording and queue its transcription, in one transaction.

        Refused before anything is stored when consent was not attested,
        meetings are off, speech to text is not set up, the type is not a
        recording, or the file is past the size cap.
        """
        if not consent_attested:
            raise BadRequestError(message=CONSENT_REQUIRED, details={"reason": "consent"})
        organization = await self._organization(ctx)
        if not organization.meetings_enabled:
            raise BadRequestError(message=MEETINGS_OFF, details={"reason": "meetings_off"})
        resolved = await self._resolved(organization)
        if resolved is None:
            raise ConfigurationError(message=NOT_CONFIGURED, details={"reason": "not_configured"})
        meeting = None
        if meeting_id is not None:
            meeting = await meeting_repo.get_meeting(
                self.db,
                organization_id=ctx.organization_id,
                user_id=ctx.subject_id,
                meeting_id=meeting_id,
            )
            if meeting is None:
                raise NotFoundError(message="Meeting not found")
            if await meeting_repo.active_opt_out_hashes(
                self.db, organization_id=ctx.organization_id, meeting_id=meeting.id
            ):
                raise BadRequestError(
                    message="An attendee opted out of recording this meeting.",
                    details={"reason": "opted_out"},
                )

        limit = settings.MEETING_MAX_UPLOAD_SIZE_MB * 1024 * 1024
        staged = await self._stage(source, limit=limit)
        try:
            mime_type = accepted_type(content_type, filename, staged.head)
            if mime_type is None:
                raise BadRequestError(
                    message="Upload an MP3, WAV, M4A, OGG, WebM, FLAC, MP4 or MOV recording.",
                    details={"reason": "unsupported_type"},
                )
            duration = await _probe_duration(staged.path)
            # Refuses a recording past the chunk ceiling before it is stored.
            plan_chunks(mime_type=mime_type, size_bytes=staged.size, duration_seconds=duration)
            recording_id = uuid4()
            storage_path = (
                f"meeting-recordings/{ctx.organization_id}/{recording_id}"
                f".{ACCEPTED_TYPES[mime_type]}"
            )
            with staged.path.open("rb") as stream:
                await get_file_storage().save_stream_at(storage_path, stream)
            now = datetime.now(UTC)
            retention_days = organization.meeting_recording_retention_days
            recording = MeetingRecording(
                id=recording_id,
                organization_id=ctx.organization_id,
                user_id=ctx.subject_id,
                meeting_id=meeting.id if meeting else None,
                title=(title or (meeting.subject if meeting else ""))[:512],
                meeting_at=meeting_at or (meeting.starts_at if meeting else None),
                filename=Path(filename).name[:512] or "recording",
                mime_type=mime_type,
                size_bytes=staged.size,
                duration_seconds=duration,
                storage_path=storage_path,
                sha256=staged.sha256,
                status="uploaded",
                consent_attested_by=ctx.subject_id,
                consent_attested_at=now,
                consent_version=CONSENT_VERSION,
                provider=resolved.provider,
                model=resolved.model,
                diarized=speech_to_text.diarizes(resolved.provider, resolved.model),
                retention_delete_after=now + timedelta(days=retention_days),
                visibility=getattr(organization, "meeting_recording_visibility", "owner"),
                attendee_emails=sorted(
                    {
                        normalize_email(email)
                        for email in (
                            [getattr(meeting, "organizer", ""), *meeting.attendees]
                            if meeting
                            else []
                        )
                        if "@" in email
                    }
                ),
                shared_user_ids=[],
                transcript_delete_after=(
                    now + timedelta(days=days)
                    if (days := getattr(
                        organization, "meeting_transcript_retention_days", None
                    ))
                    else None
                ),
                minutes_delete_after=(
                    now + timedelta(days=days)
                    if (days := getattr(
                        organization, "meeting_minutes_retention_days", None
                    ))
                    else None
                ),
                created_by_api_key_id=ctx.api_key_id,
            )
            try:
                await meeting_repo.add_recording(self.db, recording)
                await meeting_repo.add_consent_record(
                    self.db,
                    MeetingConsentRecord(
                        organization_id=ctx.organization_id,
                        meeting_id=recording.meeting_id,
                        recording_id=recording.id,
                        kind="attestation",
                        channel="upload",
                        actor_user_id=ctx.subject_id,
                        consent_version=CONSENT_VERSION,
                        details={"source": "upload"},
                    ),
                )
                await record_audit(
                    self.db,
                    actor_user_id=ctx.subject_id,
                    organization_id=ctx.organization_id,
                    action="meeting.recording_uploaded",
                    target_type="meeting_recording",
                    target_id=str(recording.id),
                    details={
                        "mime_type": mime_type,
                        "size_bytes": staged.size,
                        "provider": resolved.provider,
                        "model": resolved.model,
                        "consent_version": CONSENT_VERSION,
                        "retention_days": retention_days,
                    },
                )
                await enqueue(
                    self.db,
                    TRANSCRIBE_MEETING_RECORDING,
                    MeetingRecordingJob(
                        recording_id=recording.id, organization_id=ctx.organization_id
                    ),
                    organization_id=ctx.organization_id,
                    dedupe_key=f"transcribe-meeting-recording:{recording.id}",
                    dedupe_active=True,
                )
            except BaseException:
                # The row and job roll back with the request; the object must
                # not outlive them.
                await get_file_storage().delete(storage_path)
                raise
            return _read(recording)
        finally:
            staged.path.unlink(missing_ok=True)

    @staticmethod
    async def _stage(source: BinaryIO, *, limit: int) -> "_Staged":
        """Copy the upload to a temp file, hashing and bounding it as it goes."""

        def copy() -> _Staged:
            digest = hashlib.sha256()
            size = 0
            head = b""
            descriptor, name = tempfile.mkstemp(prefix="meeting-recording-")
            path = Path(name)
            try:
                with os.fdopen(descriptor, "wb") as out:
                    while chunk := source.read(1024 * 1024):
                        size += len(chunk)
                        if size > limit:
                            raise BadRequestError(
                                message=(
                                    "The recording is larger than "
                                    f"{settings.MEETING_MAX_UPLOAD_SIZE_MB} MiB."
                                ),
                                details={"reason": "too_large", "limit_bytes": limit},
                            )
                        if len(head) < 4096:
                            head += chunk[: 4096 - len(head)]
                        digest.update(chunk)
                        out.write(chunk)
            except BaseException:
                path.unlink(missing_ok=True)
                raise
            if size == 0:
                path.unlink(missing_ok=True)
                raise BadRequestError(
                    message="The recording is empty.", details={"reason": "empty"}
                )
            return _Staged(path=path, size=size, sha256=digest.hexdigest(), head=head)

        return await asyncio.to_thread(copy)

    def _is_admin(self, ctx: AuthContext) -> bool:
        return ctx.permissions.get(Perm.ORG_SETTINGS, Scope.NONE) is not Scope.NONE

    async def _basis(
        self, ctx: AuthContext, recording: MeetingRecording
    ) -> str | None:
        email = await meeting_repo.get_user_email(self.db, ctx.subject_id)
        return access_basis(
            owner_id=recording.user_id,
            user_id=ctx.subject_id,
            email=email,
            visibility=getattr(recording, "visibility", "owner"),
            attendee_emails=list(getattr(recording, "attendee_emails", []) or []),
            shared_user_ids=list(getattr(recording, "shared_user_ids", []) or []),
            is_admin=self._is_admin(ctx),
            excluded=recording.status == "excluded",
        )

    async def list_mine(self, ctx: AuthContext) -> list[RecordingRead]:
        """Recordings the caller may read: own, shared, attendee, org."""
        email = await meeting_repo.get_user_email(self.db, ctx.subject_id)
        rows = await meeting_repo.list_visible_recordings(
            self.db,
            organization_id=ctx.organization_id,
            user_id=ctx.subject_id,
            email=email,
            is_admin=self._is_admin(ctx),
        )
        return [_read(row) for row in rows]

    async def _mine(self, ctx: AuthContext, recording_id: UUID) -> MeetingRecording:
        """One recording the caller owns; writes stay the owner's."""
        recording = await meeting_repo.get_recording(
            self.db,
            organization_id=ctx.organization_id,
            recording_id=recording_id,
            user_id=ctx.subject_id,
        )
        if recording is None:
            raise NotFoundError(message="Recording not found")
        return recording

    async def _visible(
        self, ctx: AuthContext, recording_id: UUID
    ) -> tuple[MeetingRecording, str]:
        recording = await meeting_repo.get_recording(
            self.db, organization_id=ctx.organization_id, recording_id=recording_id
        )
        if recording is None:
            raise NotFoundError(message="Recording not found")
        basis = await self._basis(ctx, recording)
        if basis is None:
            # No existence leak: another person's recording is not found.
            # (No denial audit: it would roll back with the refusal.)
            raise NotFoundError(message="Recording not found")
        return recording, basis

    async def get_mine(self, ctx: AuthContext, recording_id: UUID) -> RecordingDetail:
        recording, basis = await self._visible(ctx, recording_id)
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action="meeting.recording_read",
            target_type="meeting_recording",
            target_id=str(recording.id),
            details={"basis": basis},
        )
        return RecordingDetail.model_validate(recording)

    async def download_audio(
        self, ctx: AuthContext, recording_id: UUID
    ) -> tuple[object, str, str]:
        """The stored audio as a stream, for a reader who may read it."""
        recording, basis = await self._visible(ctx, recording_id)
        if not recording.storage_path:
            raise NotFoundError(message="The recording's audio has been deleted.")
        stream = await get_file_storage().open_stream(recording.storage_path)
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action="meeting.recording_downloaded",
            target_type="meeting_recording",
            target_id=str(recording.id),
            details={"basis": basis, "kind": "audio"},
        )
        return stream, recording.mime_type, recording.filename

    async def download_transcript(
        self, ctx: AuthContext, recording_id: UUID
    ) -> tuple[str, str]:
        recording, basis = await self._visible(ctx, recording_id)
        if not recording.transcript:
            raise NotFoundError(message="This recording has no transcript.")
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action="meeting.recording_downloaded",
            target_type="meeting_recording",
            target_id=str(recording.id),
            details={"basis": basis, "kind": "transcript"},
        )
        stem = Path(recording.filename).stem or "recording"
        return recording.transcript, f"{stem}-transcript.txt"

    async def update_sharing(
        self, ctx: AuthContext, recording_id: UUID, data: RecordingSharingUpdate
    ) -> RecordingRead:
        """Set who may read one recording. Its owner alone."""
        recording = await self._mine(ctx, recording_id)
        if recording.status == "excluded":
            raise ConflictError(
                message="An excluded recording cannot be shared.",
                details={"reason": "excluded"},
            )
        if data.visibility not in VISIBILITIES:
            raise BadRequestError(
                message="Visibility is owner, attendees or org.",
                details={"reason": "invalid_visibility"},
            )
        shared = list(dict.fromkeys(data.shared_user_ids))
        members = await meeting_repo.member_user_ids(
            self.db, organization_id=ctx.organization_id, user_ids=shared
        )
        if set(shared) - members:
            raise BadRequestError(
                message="Share with members of this organization only.",
                details={"reason": "unknown_member"},
            )
        await meeting_repo.update_recording(
            self.db,
            recording,
            visibility=data.visibility,
            shared_user_ids=[str(user_id) for user_id in shared],
        )
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action="meeting.recording_sharing_updated",
            target_type="meeting_recording",
            target_id=str(recording.id),
            details={"visibility": data.visibility, "shared_with": len(shared)},
        )
        return _read(recording)

    async def set_legal_hold(
        self, ctx: AuthContext, recording_id: UUID, data: LegalHoldUpdate
    ) -> RecordingRead:
        """Place or release a legal hold. Owner/Admin only."""
        if not self._is_admin(ctx):
            raise AuthorizationError(
                message="Only an Owner or Admin can place a legal hold."
            )
        recording = await meeting_repo.get_recording(
            self.db, organization_id=ctx.organization_id, recording_id=recording_id
        )
        if recording is None:
            raise NotFoundError(message="Recording not found")
        await meeting_repo.update_recording(
            self.db,
            recording,
            legal_hold=data.held,
            legal_hold_by=ctx.subject_id if data.held else None,
            legal_hold_at=datetime.now(UTC) if data.held else None,
            legal_hold_reason=data.reason.strip()[:512] if data.held else "",
        )
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action="meeting.recording_legal_hold",
            target_type="meeting_recording",
            target_id=str(recording.id),
            details={"held": data.held},
        )
        return _read(recording)

    async def opt_out_recording(
        self, ctx: AuthContext, recording_id: UUID
    ) -> OptOutRead:
        """An attendee excludes this recording and its content goes."""
        recording = await meeting_repo.get_recording(
            self.db, organization_id=ctx.organization_id, recording_id=recording_id
        )
        if recording is None:
            raise NotFoundError(message="Recording not found")
        email = await meeting_repo.get_user_email(self.db, ctx.subject_id)
        attendees = {
            normalize_email(item)
            for item in (getattr(recording, "attendee_emails", []) or [])
        }
        if normalize_email(email) not in attendees and recording.user_id != ctx.subject_id:
            raise NotFoundError(message="Recording not found")
        await meeting_repo.add_consent_record(
            self.db,
            MeetingConsentRecord(
                organization_id=ctx.organization_id,
                meeting_id=recording.meeting_id,
                recording_id=recording.id,
                kind="opt_out",
                channel="console",
                actor_user_id=ctx.subject_id,
                attendee_hash=attendee_hash(email) if email else None,
                consent_version=CONSENT_VERSION,
                details={"action": "exclude_recording"},
            ),
        )
        excluded = await exclude_recording(
            self.db, recording, actor_user_id=ctx.subject_id
        )
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action="meeting.recording_opted_out",
            target_type="meeting_recording",
            target_id=str(recording.id),
            details={"excluded": excluded, "legal_hold": bool(recording.legal_hold)},
        )
        return OptOutRead(
            action="exclude_recording", recording_excluded=excluded
        )

    async def delete_content(
        self, ctx: AuthContext, recording_id: UUID
    ) -> RecordingRead:
        """Delete audio, transcript and minutes now (delete-on-request).

        The owner or an Owner/Admin; a legal hold refuses, and the row
        stays as the record that content existed and was deleted.
        """
        recording = await meeting_repo.get_recording(
            self.db, organization_id=ctx.organization_id, recording_id=recording_id
        )
        if recording is None or (
            recording.user_id != ctx.subject_id and not self._is_admin(ctx)
        ):
            raise NotFoundError(message="Recording not found")
        if getattr(recording, "legal_hold", False):
            raise ConflictError(
                message="This recording is under legal hold.",
                details={"reason": "legal_hold"},
            )
        await exclude_recording(
            self.db, recording, actor_user_id=ctx.subject_id, status="done"
        )
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action="meeting.recording_content_deleted",
            target_type="meeting_recording",
            target_id=str(recording.id),
            details={},
        )
        return _read(recording)

    async def delete_audio(self, ctx: AuthContext, recording_id: UUID) -> RecordingRead:
        """Delete the audio now; its transcript and minutes stay."""
        recording = await meeting_repo.get_recording(
            self.db, organization_id=ctx.organization_id, recording_id=recording_id
        )
        if recording is None or (
            recording.user_id != ctx.subject_id and not self._is_admin(ctx)
        ):
            raise NotFoundError(message="Recording not found")
        if getattr(recording, "legal_hold", False):
            raise ConflictError(
                message="This recording is under legal hold.",
                details={"reason": "legal_hold"},
            )
        if recording.status in ("uploaded", "transcribing"):
            raise ConflictError(
                message="The recording is still being transcribed.",
                details={"reason": "in_progress"},
            )
        await _delete_audio(self.db, recording, actor_user_id=ctx.subject_id)
        return _read(recording)

    async def retry(self, ctx: AuthContext, recording_id: UUID) -> RecordingRead:
        """Queue the stage that failed, without redoing the stages that held."""
        recording = await self._mine(ctx, recording_id)
        if recording.status == "excluded":
            raise ConflictError(
                message="An excluded recording cannot be processed.",
                details={"reason": "excluded"},
            )
        if recording.status in ("uploaded", "transcribing", "summarizing"):
            raise ConflictError(
                message="The recording is already being processed.",
                details={"reason": "in_progress"},
            )
        if recording.transcript is None:
            if not recording.storage_path:
                raise BadRequestError(message=AUDIO_GONE, details={"reason": "audio_deleted"})
            await meeting_repo.update_recording(
                self.db, recording, status="uploaded", error_stage=None, error_reason=None
            )
            await enqueue(
                self.db,
                TRANSCRIBE_MEETING_RECORDING,
                MeetingRecordingJob(recording_id=recording.id, organization_id=ctx.organization_id),
                organization_id=ctx.organization_id,
                dedupe_key=f"transcribe-meeting-recording:{recording.id}",
                dedupe_active=True,
            )
        elif recording.summary is None or recording.minutes_error:
            await meeting_repo.update_recording(
                self.db,
                recording,
                status="transcribed",
                error_stage=None,
                error_reason=None,
            )
            await enqueue(
                self.db,
                SUMMARIZE_MEETING_RECORDING,
                MeetingRecordingJob(recording_id=recording.id, organization_id=ctx.organization_id),
                organization_id=ctx.organization_id,
                dedupe_key=f"summarize-meeting-recording:{recording.id}",
                dedupe_active=True,
            )
        else:
            raise ConflictError(
                message="The recording is already done.", details={"reason": "done"}
            )
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action="meeting.recording_retried",
            target_type="meeting_recording",
            target_id=str(recording.id),
            details={"status": recording.status},
        )
        return _read(recording)


@dataclass(frozen=True)
class _Staged:
    path: Path
    size: int
    sha256: str
    head: bytes


async def _delete_audio(
    db: AsyncSession, recording: MeetingRecording, *, actor_user_id: UUID | None
) -> None:
    """Remove the stored audio and say so on the row and in the audit."""
    if not recording.storage_path:
        return
    await get_file_storage().delete(recording.storage_path)
    await meeting_repo.update_recording(
        db, recording, storage_path=None, audio_deleted_at=datetime.now(UTC)
    )
    await record_audit(
        db,
        actor_user_id=actor_user_id,
        organization_id=recording.organization_id,
        action="meeting.recording_audio_deleted",
        target_type="meeting_recording",
        target_id=str(recording.id),
        details={"size_bytes": recording.size_bytes},
    )


async def _delete_minutes_record(
    db: AsyncSession, recording: MeetingRecording
) -> bool:
    """Delete the filed Minutes record, as its owner; True when it is gone.

    Best effort in a savepoint: a table the owner can no longer write
    leaves the record in place and says so by returning False, so the
    caller keeps the deadline and retries rather than claiming a
    deletion that did not happen. The table's own history keeps its
    delete snapshot - that is the tables design, and it is flagged in
    the docs rather than silently promised away.
    """
    if recording.minutes_table_id is None or recording.minutes_record_id is None:
        return True
    try:
        ctx = await job_context(
            db,
            organization_id=recording.organization_id,
            user_id=recording.user_id,
            api_key_id=recording.created_by_api_key_id,
        )
        if ctx is None:
            return False
        async with db.begin_nested():
            await VirtualTableService(db).delete_record(
                ctx,
                recording.minutes_table_id,
                recording.minutes_record_id,
                expected_revision=None,
                operation_key=f"meeting-recording-delete:{recording.id}",
            )
    except AppException:
        return False
    await meeting_repo.update_recording(
        db, recording, minutes_record_id=None, minutes_table_id=None
    )
    return True


async def exclude_recording(
    db: AsyncSession,
    recording: MeetingRecording,
    *,
    actor_user_id: UUID | None,
    status: str = "excluded",
) -> bool:
    """Delete a recording's content; True when nothing is left to read.

    Under a legal hold the content is quarantined instead - status
    `excluded`, readable by an Owner or Admin alone - and False says
    so. The filed Minutes record is deleted first; if that fails the
    transcript and summary still go here and the failure is audited.
    """
    if getattr(recording, "legal_hold", False):
        await meeting_repo.update_recording(
            db, recording, status=status, excluded_at=datetime.now(UTC)
        )
        return False
    minutes_gone = await _delete_minutes_record(db, recording)
    if recording.storage_path:
        await get_file_storage().delete(recording.storage_path)
    now = datetime.now(UTC)
    await meeting_repo.update_recording(
        db,
        recording,
        status=status,
        storage_path=None,
        audio_deleted_at=recording.audio_deleted_at or now,
        transcript=None,
        chunk_texts=[],
        chunks_done=0,
        summary=None,
        transcript_deleted_at=now,
        minutes_deleted_at=now,
        excluded_at=now if status == "excluded" else recording.excluded_at,
        minutes_error=None if minutes_gone else recording.minutes_error,
    )
    if not minutes_gone:
        await record_audit(
            db,
            actor_user_id=actor_user_id,
            organization_id=recording.organization_id,
            action="meeting.minutes_record_delete_failed",
            target_type="meeting_recording",
            target_id=str(recording.id),
            details={},
        )
    return minutes_gone


# --- The worker pipeline ------------------------------------------------------


async def _fail(
    recording_id: UUID, organization_id: UUID, *, stage: str, reason: str
) -> None:
    async with get_worker_db_context() as db:
        recording = await meeting_repo.get_recording(
            db, organization_id=organization_id, recording_id=recording_id
        )
        if recording is None or recording.status in ("done", "excluded"):
            return
        await meeting_repo.update_recording(
            db, recording, status="failed", error_stage=stage, error_reason=reason[:500]
        )
        await record_audit(
            db,
            actor_user_id=None,
            organization_id=organization_id,
            action="meeting.recording_failed",
            target_type="meeting_recording",
            target_id=str(recording_id),
            details={"stage": stage},
        )


async def _segment(source: Path, directory: Path) -> list[Path]:
    """Cut the audio track into ten-minute mono MP3 segments with ffmpeg."""
    binary = shutil.which("ffmpeg")
    if binary is None:
        raise BadRequestError(message=NO_FFMPEG, details={"reason": "ffmpeg_missing"})
    pattern = directory / "chunk-%03d.mp3"
    command = [
        binary,
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-i",
        str(source),
        "-vn",
        "-map",
        "0:a:0",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "48k",
        "-f",
        "segment",
        "-segment_time",
        str(CHUNK_SECONDS),
        "-reset_timestamps",
        "1",
        str(pattern),
    ]
    try:
        async with asyncio.timeout(1800):
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            code = await process.wait()
    except (OSError, TimeoutError) as exc:
        raise BadRequestError(
            message="The recording could not be prepared for transcription.",
            details={"reason": "ffmpeg_failed"},
        ) from exc
    chunks = sorted(directory.glob("chunk-*.mp3"))
    if code != 0 or not chunks:
        raise BadRequestError(
            message=(
                "No audio track could be read from this recording. "
                "Upload the audio, or a video with sound."
            ),
            details={"reason": "no_audio"},
        )
    if len(chunks) > MAX_CHUNKS:
        raise BadRequestError(
            message=f"The recording is longer than {MAX_CHUNKS * CHUNK_SECONDS // 3600} hours.",
            details={"reason": "too_long"},
        )
    return chunks


async def transcribe_recording(recording_id: UUID, organization_id: UUID) -> None:
    """Transcribe one recording chunk by chunk, then queue its minutes.

    Never raises: a refusal is the recording's `error_stage`/`error_reason`,
    and each chunk's text is committed as it lands so a retry resumes.
    """
    try:
        await _transcribe(recording_id, organization_id)
    except AppException as exc:
        stage = str((exc.details or {}).get("stage") or "transcription")
        await _fail(recording_id, organization_id, stage=stage, reason=exc.message)
    except Exception:
        logger.exception(
            "meeting_recording_transcribe_failed", extra={"recording_id": str(recording_id)}
        )
        await _fail(
            recording_id,
            organization_id,
            stage="transcription",
            reason="Transcription stopped before it finished. Retry the recording.",
        )


async def _transcribe(recording_id: UUID, organization_id: UUID) -> None:
    async with get_worker_db_context() as db:
        recording = await meeting_repo.get_recording(
            db, organization_id=organization_id, recording_id=recording_id
        )
        if recording is None or recording.status not in ("uploaded", "failed"):
            return
        if not recording.storage_path:
            raise BadRequestError(message=AUDIO_GONE, details={"reason": "audio_deleted"})
        organization = await meeting_repo.get_organization(db, organization_id)
        if organization is None:
            return
        service = MeetingRecordingService(db)
        resolved = await service._resolved(organization)
        if resolved is None:
            raise ConfigurationError(
                message=NOT_CONFIGURED,
                details={"reason": "not_configured", "stage": "transcription"},
            )
        await meeting_repo.update_recording(
            db,
            recording,
            status="transcribing",
            error_stage=None,
            error_reason=None,
            provider=resolved.provider,
            model=resolved.model,
            diarized=speech_to_text.diarizes(resolved.provider, resolved.model),
        )
        snapshot = _Snapshot.of(recording)
        done = {int(str(chunk["index"])): chunk for chunk in recording.chunk_texts}

    with tempfile.TemporaryDirectory(prefix="meeting-recording-") as name:
        directory = Path(name)
        source = directory / f"source.{ACCEPTED_TYPES[snapshot.mime_type]}"
        with source.open("wb") as out:
            async for piece in await get_file_storage().open_stream(snapshot.storage_path):
                out.write(piece)
        if needs_ffmpeg(mime_type=snapshot.mime_type, size_bytes=snapshot.size_bytes):
            paths = await _segment(source, directory)
            pieces = [
                (index, index * CHUNK_SECONDS, path, "audio/mpeg")
                for index, path in enumerate(paths)
            ]
        else:
            pieces = [(0, 0.0, source, snapshot.mime_type)]

        async with get_worker_db_context() as db:
            recording = await meeting_repo.get_recording(
                db, organization_id=organization_id, recording_id=recording_id
            )
            if recording is None:
                return
            await meeting_repo.update_recording(
                db, recording, chunks_total=len(pieces), chunks_done=len(done)
            )

        for index, start, path, mime_type in pieces:
            if index in done:
                continue
            done[index] = await _transcribe_chunk(
                recording_id=recording_id,
                organization_id=organization_id,
                user_id=snapshot.user_id,
                resolved=resolved,
                index=index,
                start_seconds=start,
                content=path.read_bytes(),
                mime_type=mime_type,
            )

    transcript = join_transcript(list(done.values()))
    if not transcript:
        raise BadRequestError(
            message="No speech was heard in the recording.",
            details={"reason": "empty", "stage": "transcription"},
        )
    async with get_worker_db_context() as db:
        recording = await meeting_repo.get_recording(
            db, organization_id=organization_id, recording_id=recording_id
        )
        if recording is None:
            return
        organization = await meeting_repo.get_organization(db, organization_id)
        await meeting_repo.update_recording(
            db,
            recording,
            status="transcribed",
            transcript=transcript,
            chunks_total=len(pieces),
            chunks_done=len(done),
            chunk_texts=[done[index] for index in sorted(done)],
        )
        await record_audit(
            db,
            actor_user_id=None,
            organization_id=organization_id,
            action="meeting.recording_transcribed",
            target_type="meeting_recording",
            target_id=str(recording_id),
            details={
                "chunks": len(pieces),
                "provider": resolved.provider,
                "model": resolved.model,
                "diarized": recording.diarized,
                "speakers": len(speaker_labels(list(done.values()))),
                "transcript_chars": len(transcript),
            },
        )
        await enqueue(
            db,
            SUMMARIZE_MEETING_RECORDING,
            MeetingRecordingJob(recording_id=recording_id, organization_id=organization_id),
            organization_id=organization_id,
            dedupe_key=f"summarize-meeting-recording:{recording_id}",
            dedupe_active=True,
        )
        if organization is not None and organization.meeting_recording_retention_days == 0:
            await _delete_audio(db, recording, actor_user_id=None)


@dataclass(frozen=True)
class _Snapshot:
    user_id: UUID
    storage_path: str
    mime_type: str
    size_bytes: int

    @classmethod
    def of(cls, recording: MeetingRecording) -> "_Snapshot":
        assert recording.storage_path is not None
        return cls(
            user_id=recording.user_id,
            storage_path=recording.storage_path,
            mime_type=recording.mime_type,
            size_bytes=recording.size_bytes,
        )


async def _transcribe_chunk(
    *,
    recording_id: UUID,
    organization_id: UUID,
    user_id: UUID,
    resolved: ResolvedSpeechToText,
    index: int,
    start_seconds: float,
    content: bytes,
    mime_type: str,
) -> dict[str, object]:
    """One chunk through the provider, its usage and text committed together.

    A chunk with no speech is empty text, not a failure: silence between
    speakers is part of a meeting. Every other refusal fails the recording,
    with the chunks before it kept for the retry. Where the pair diarizes,
    speaker labels are asked for and the segments are stored beside the
    text, so a retry resumes with labels intact and never re-pays.
    """
    extension = RECORDING_EXTENSIONS[mime_type]
    call = transcription_usage.TranscriptionCall(
        organization_id=organization_id,
        surface="meeting",
        provider=resolved.provider,
        model=resolved.model,
        requested_by_user_id=user_id,
        secret_id=resolved.secret_id,
    )
    started = time.monotonic()
    async with get_worker_db_context() as db:
        try:
            result = await TranscriptionService(db).transcribe(
                Recording(
                    content=content,
                    filename=f"chunk-{index:03d}.{extension}",
                    mime_type=mime_type,
                ),
                organization_id=organization_id,
                provider=resolved.provider,
                model=resolved.model,
                secret_id=resolved.secret_id,
                shared_key=resolved.shared_key,
                language=resolved.language,
                diarize=speech_to_text.diarizes(resolved.provider, resolved.model),
                timeout_seconds=CHUNK_TIMEOUT_SECONDS,
            )
        except AppException as exc:
            await transcription_usage.record(
                db,
                call,
                input_bytes=len(content),
                audio_seconds=None,
                duration_ms=int((time.monotonic() - started) * 1000),
                failure=exc,
            )
            if (exc.details or {}).get("reason") == "empty":
                chunk: dict[str, object] = {
                    "index": index,
                    "start_seconds": start_seconds,
                    "text": "",
                }
                await _store_chunk(db, recording_id, organization_id, chunk)
                return chunk
            raise
        await transcription_usage.record(
            db,
            call,
            input_bytes=len(content),
            audio_seconds=result.audio_seconds,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        chunk = {"index": index, "start_seconds": start_seconds, "text": result.text}
        if result.segments:
            chunk["segments"] = [
                {
                    "speaker": segment.speaker,
                    "start_seconds": segment.start_seconds,
                    "end_seconds": segment.end_seconds,
                    "text": segment.text,
                }
                for segment in result.segments
            ]
        await _store_chunk(db, recording_id, organization_id, chunk)
        return chunk


async def _store_chunk(
    db: AsyncSession,
    recording_id: UUID,
    organization_id: UUID,
    chunk: dict[str, object],
) -> None:
    recording = await meeting_repo.get_recording(
        db, organization_id=organization_id, recording_id=recording_id
    )
    if recording is None:
        return
    index = int(str(chunk["index"]))
    chunks = [kept for kept in recording.chunk_texts if int(str(kept["index"])) != index]
    chunks.append(chunk)
    chunks.sort(key=lambda chunk: int(str(chunk["index"])))
    await meeting_repo.update_recording(
        db, recording, chunk_texts=chunks, chunks_done=len(chunks)
    )


async def summarize_recording(recording_id: UUID, organization_id: UUID) -> None:
    """Write the minutes for one transcribed recording. Never raises."""
    try:
        await _summarize(recording_id, organization_id)
    except AppException as exc:
        await _fail(recording_id, organization_id, stage="summarizing", reason=exc.message)
    except Exception:
        logger.exception(
            "meeting_recording_summarize_failed", extra={"recording_id": str(recording_id)}
        )
        await _fail(
            recording_id,
            organization_id,
            stage="summarizing",
            reason="Writing the minutes stopped before it finished. Retry the recording.",
        )


async def _summarize(recording_id: UUID, organization_id: UUID) -> None:
    async with get_worker_db_context() as db:
        recording = await meeting_repo.get_recording(
            db, organization_id=organization_id, recording_id=recording_id
        )
        if recording is None or recording.status not in ("transcribed", "failed", "done"):
            return
        if not recording.transcript:
            return
        try:
            ctx = await job_context(
                db,
                organization_id=organization_id,
                user_id=recording.user_id,
                api_key_id=recording.created_by_api_key_id,
            )
        except AuthenticationError as exc:
            raise BadRequestError(message=exc.message) from exc
        if ctx is None:
            raise BadRequestError(message=REQUESTER_GONE)
        await meeting_repo.update_recording(
            db, recording, status="summarizing", error_stage=None, error_reason=None
        )
        minutes = (
            MeetingMinutes.model_validate(recording.summary)
            if recording.summary is not None
            else None
        )
        if minutes is None:
            prompt = minutes_prompt(recording)
            result = await SystemAgentRunner(db).run(
                ctx,
                key=MEETING_MINUTES.key,
                prompt=prompt,
                output_type=MeetingMinutes,
            )
            minutes = result.output
            await meeting_repo.update_recording(
                db, recording, summary=minutes.model_dump(mode="json")
            )
        await _file_minutes(db, ctx, recording, minutes)
        await meeting_repo.update_recording(db, recording, status="done")
        await record_audit(
            db,
            actor_user_id=None,
            organization_id=organization_id,
            action="meeting.recording_minutes_written",
            target_type="meeting_recording",
            target_id=str(recording_id),
            details={
                "decisions": len(minutes.decisions),
                "actions": len(minutes.actions),
                "minutes_record_filed": recording.minutes_record_id is not None,
            },
        )


async def _file_minutes(
    db: AsyncSession, ctx: AuthContext, recording: MeetingRecording, minutes: MeetingMinutes
) -> None:
    """Upsert the minutes into the organization's Minutes table, if it set one.

    A table that cannot be written is `minutes_error` on a done recording,
    not a failed one: the minutes exist, and retrying files them without
    paying the model again.
    """
    organization = await meeting_repo.get_organization(db, recording.organization_id)
    if organization is None or organization.meeting_minutes_table_id is None:
        await meeting_repo.update_recording(
            db, recording, minutes_error=MINUTES_UNCONFIGURED
        )
        return
    table_id = organization.meeting_minutes_table_id
    mapping = dict(organization.meeting_minutes_columns or {})
    transcript = recording.transcript or ""
    # A record holds about a megabyte; leave room for the other cells.
    fits = len(transcript.encode()) < 900_000
    note = None
    if "transcript" in mapping and not fits:
        note = (
            "The full transcript is too long for this record; it is kept on "
            "the recording under Meetings."
        )
    body = minutes_body(
        minutes,
        transcript_note=note,
        speakers=speaker_labels(recording.chunk_texts) if recording.diarized else None,
    )
    values = minutes_values(recording, minutes, mapping, transcript_fits=fits)
    external_id = f"meeting-recording:{recording.id}"
    operation_key = (
        f"meeting-recording:{recording.id}:"
        f"{hashlib.sha256(body.encode()).hexdigest()[:16]}"
    )
    tables = VirtualTableService(db)
    try:
        # The write runs in a savepoint: a refusal (a mapped column archived,
        # a value that does not fit its column) must not take the summary
        # stored above with it.
        async with db.begin_nested():
            write = await tables.upsert_record_cells(
                ctx, table_id, external_id, values, operation_key=operation_key
            )
            current = await tables.get_record_body(ctx, table_id, write.record.id)
            if current.body_markdown != body:
                await tables.update_record_body(
                    ctx,
                    table_id,
                    write.record.id,
                    RecordBodyUpdate(
                        body_markdown=body, expected_revision=current.body_revision
                    ),
                )
    except AppException as exc:
        await meeting_repo.update_recording(
            db,
            recording,
            minutes_error=f"The minutes could not be filed: {exc.message}"[:500],
        )
        return
    await meeting_repo.update_recording(
        db,
        recording,
        minutes_table_id=table_id,
        minutes_record_id=write.record.id,
        minutes_error=None,
    )


async def sweep_recording_retention() -> int:
    """Enforce audio, transcript and minutes retention; return parts deleted.

    Each deadline was stamped at capture. A legal hold suspends all of
    them. Transcript expiry also deletes the filed Minutes record,
    which may carry a transcript cell; the summary on the recording
    stays until its own minutes deadline. A Minutes record that cannot
    be deleted keeps its deadline and is retried next sweep, audited.
    """
    removed = 0
    async with get_worker_db_context() as db:
        now = datetime.now(UTC)
        due = await meeting_repo.list_retention_due(db, now=now)
        for recording in due:
            actions = retention_actions(
                now=now,
                audio_delete_after=recording.retention_delete_after,
                transcript_delete_after=getattr(
                    recording, "transcript_delete_after", None
                ),
                minutes_delete_after=getattr(recording, "minutes_delete_after", None),
                has_audio=bool(recording.storage_path)
                and (
                    recording.transcript is not None
                    or recording.status in ("done", "failed")
                ),
                has_transcript=recording.transcript is not None,
                has_minutes=recording.summary is not None
                or recording.minutes_record_id is not None,
                legal_hold=bool(getattr(recording, "legal_hold", False)),
                excluded=recording.status == "excluded",
            )
            for action in actions:
                if action == "audio":
                    await _delete_audio(db, recording, actor_user_id=None)
                    removed += 1
                elif action == "transcript":
                    if not await _delete_minutes_record(db, recording):
                        await record_audit(
                            db,
                            actor_user_id=None,
                            organization_id=recording.organization_id,
                            action="meeting.minutes_record_delete_failed",
                            target_type="meeting_recording",
                            target_id=str(recording.id),
                            details={"retention": "transcript"},
                        )
                        continue
                    await meeting_repo.update_recording(
                        db,
                        recording,
                        transcript=None,
                        chunk_texts=[],
                        chunks_done=0,
                        transcript_deleted_at=now,
                    )
                    removed += 1
                elif action == "minutes":
                    if not await _delete_minutes_record(db, recording):
                        await record_audit(
                            db,
                            actor_user_id=None,
                            organization_id=recording.organization_id,
                            action="meeting.minutes_record_delete_failed",
                            target_type="meeting_recording",
                            target_id=str(recording.id),
                            details={"retention": "minutes"},
                        )
                        continue
                    await meeting_repo.update_recording(
                        db, recording, summary=None, minutes_deleted_at=now
                    )
                    removed += 1
                await record_audit(
                    db,
                    actor_user_id=None,
                    organization_id=recording.organization_id,
                    action="meeting.recording_retention_deleted",
                    target_type="meeting_recording",
                    target_id=str(recording.id),
                    details={"part": action},
                )
    if removed:
        logger.info("meeting_recording_retention_expired", extra={"removed": removed})
    return removed

async def settle_lost_recording(job: MeetingRecordingJob, reason: str) -> None:
    """Fail a recording whose job ended without its handler ending it."""
    del reason
    async with get_worker_db_context() as db:
        recording = await meeting_repo.get_recording(
            db, organization_id=job.organization_id, recording_id=job.recording_id
        )
        if recording is None or recording.status not in (
            "uploaded",
            "transcribing",
            "transcribed",
            "summarizing",
        ):
            return
        stage = "summarizing" if recording.transcript else "transcription"
    await _fail(
        job.recording_id,
        job.organization_id,
        stage=stage,
        reason="Processing stopped before it finished. Retry the recording.",
    )
