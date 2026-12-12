"""Consent, notice, retention and access rules for meetings (#457, slice 5).

Pure rules, kept apart from the services that apply them so the state
machine can be proved without a database: how a notice template renders,
who may see a recording, what an opt-out does at each stage, and which
retention deadlines a sweep owes. Nothing here sends anything - the email
notice is text an organizer can send, and the chat notice is posted by
the bot service when the provider admits the bot.
"""

import hashlib
import re
from datetime import UTC, datetime
from typing import Literal

Visibility = Literal["owner", "attendees", "org"]
VISIBILITIES = ("owner", "attendees", "org")

NOTICE_PLACEHOLDERS = (
    "bot_name",
    "organization",
    "meeting_title",
    "starts_at",
    "organizer",
    "retention_days",
)
"""The only substitutions a notice template may name."""

DEFAULT_CHAT_NOTICE = (
    "{bot_name} is recording this meeting for transcription and minutes. "
    "Leave the meeting if you do not consent to being recorded."
)
DEFAULT_EMAIL_NOTICE = (
    "Subject: {meeting_title} will be recorded\n\n"
    "{bot_name} will join {meeting_title} at {starts_at} and record it for "
    "transcription and minutes for {organization}. The recording audio is "
    "kept for {retention_days} days. If you do not consent to being "
    "recorded, tell {organizer} before the meeting or leave when the bot "
    "joins; an opt-out stops the bot and excludes the recording."
)

_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


def normalize_email(value: str) -> str:
    """One attendee identity, however the calendar spelled it."""
    return value.strip().lower()


def attendee_hash(email: str) -> str:
    """Consent records name an attendee by hash, never by address."""
    return hashlib.sha256(normalize_email(email).encode()).hexdigest()


def template_errors(template: str, *, channel: str) -> list[str]:
    """Why a notice template may not be saved, in the words shown to its author.

    A template that drops the recording disclosure, or (for email) the
    opt-out, is refused: customization may reword the notice, never
    remove what makes it a notice.
    """
    errors: list[str] = []
    unknown = sorted(set(_PLACEHOLDER.findall(template)) - set(NOTICE_PLACEHOLDERS))
    if unknown:
        errors.append(
            "Unknown placeholder(s): "
            + ", ".join("{" + name + "}" for name in unknown)
            + ". Use "
            + ", ".join("{" + name + "}" for name in NOTICE_PLACEHOLDERS)
            + "."
        )
    lowered = template.lower()
    if "record" not in lowered:
        errors.append("The notice must say the meeting is recorded.")
    if channel == "email" and not any(
        word in lowered for word in ("opt out", "opt-out", "do not consent", "leave")
    ):
        errors.append("The email notice must say how to opt out.")
    if channel == "chat" and len(template) > 1000:
        errors.append("The chat notice is at most 1000 characters.")
    if channel == "email" and len(template) > 5000:
        errors.append("The email notice is at most 5000 characters.")
    return errors


def render_notice(
    template: str,
    *,
    channel: str,
    bot_name: str,
    organization: str,
    meeting_title: str,
    starts_at: datetime | None,
    organizer: str,
    retention_days: int,
) -> str:
    """One notice as participants read it; a blank template is the default."""
    text = template.strip() or (
        DEFAULT_CHAT_NOTICE if channel == "chat" else DEFAULT_EMAIL_NOTICE
    )
    values = {
        "bot_name": bot_name,
        "organization": organization,
        "meeting_title": meeting_title or "this meeting",
        "starts_at": starts_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
        if starts_at is not None
        else "the scheduled time",
        "organizer": organizer or "the organizer",
        "retention_days": str(retention_days),
    }
    return _PLACEHOLDER.sub(lambda match: values.get(match.group(1), match.group(0)), text)


def template_fingerprint(template: str, *, channel: str) -> str:
    """Which wording a consent record was made under, without keeping it twice."""
    text = template.strip() or (
        DEFAULT_CHAT_NOTICE if channel == "chat" else DEFAULT_EMAIL_NOTICE
    )
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def access_basis(
    *,
    owner_id: object,
    user_id: object,
    email: str,
    visibility: str,
    attendee_emails: list[str],
    shared_user_ids: list[str],
    is_admin: bool,
    excluded: bool,
) -> str | None:
    """Why this person may read a recording, or None when they may not.

    An excluded recording (an attendee opted out) is readable by nobody
    but an Owner or Admin holding it under legal hold; its content is
    deleted unless a hold kept it, and the hold is theirs to answer for.
    """
    if excluded:
        return "admin" if is_admin else None
    if str(owner_id) == str(user_id):
        return "owner"
    if str(user_id) in shared_user_ids:
        return "shared"
    if visibility == "org":
        return "org"
    if visibility == "attendees" and normalize_email(email) in {
        normalize_email(item) for item in attendee_emails
    }:
        return "attendee"
    if is_admin:
        return "admin"
    return None


OptOutAction = Literal["cancel_bot", "leave_and_exclude", "exclude_recording", "record_only"]


def opt_out_action(*, bot_status: str | None, has_recording: bool) -> OptOutAction:
    """What an attendee opt-out does, by how far the capture has got.

    Before the bot joins it is simply called off. While it is in the
    meeting it leaves and whatever it captured is excluded, including a
    recording the provider delivers afterwards. Once a recording exists
    the recording itself is excluded: audio, transcript and minutes go.
    """
    if bot_status in ("scheduled", "joining", "waiting_room"):
        return "cancel_bot"
    if bot_status in ("recording", "importing"):
        return "leave_and_exclude"
    if has_recording:
        return "exclude_recording"
    return "record_only"


def retention_actions(
    *,
    now: datetime,
    audio_delete_after: datetime | None,
    transcript_delete_after: datetime | None,
    minutes_delete_after: datetime | None,
    has_audio: bool,
    has_transcript: bool,
    has_minutes: bool,
    legal_hold: bool,
    excluded: bool,
) -> tuple[str, ...]:
    """Which parts a retention sweep owes this recording right now.

    A legal hold suspends every deadline; the deadlines themselves are
    kept, so releasing the hold makes the sweep owe them at once rather
    than granting a fresh period. An excluded recording has already had
    its content deleted (or is held), so the sweep owes it nothing.
    """
    if legal_hold or excluded:
        return ()
    actions: list[str] = []
    if has_audio and audio_delete_after is not None and audio_delete_after <= now:
        actions.append("audio")
    if has_transcript and transcript_delete_after is not None and transcript_delete_after <= now:
        actions.append("transcript")
    if has_minutes and minutes_delete_after is not None and minutes_delete_after <= now:
        actions.append("minutes")
    return tuple(actions)


MINUTES_ROLES = ("title", "date", "attendees", "speakers", "transcript", "summary", "actions")
"""The column roles an organization may map on its Minutes table."""

ROLE_TYPES: dict[str, tuple[str, ...]] = {
    "title": ("text", "long_text", "rich_text"),
    "date": ("date", "datetime", "text"),
    "attendees": ("text", "long_text", "rich_text"),
    "speakers": ("text", "long_text", "rich_text"),
    "transcript": ("long_text", "rich_text", "text"),
    "summary": ("long_text", "rich_text", "text"),
    "actions": ("long_text", "rich_text", "text"),
}


def mapping_errors(
    mapping: dict[str, str], columns: list[dict[str, object]]
) -> list[str]:
    """Why a Minutes column mapping may not be saved against this table.

    `columns` is the table's live schema as plain dicts (`id`, `label`,
    `type`, `archived`), so the rule is provable without a table row.
    """
    errors: list[str] = []
    by_id = {str(column["id"]): column for column in columns}
    seen: dict[str, str] = {}
    for role, column_id in sorted(mapping.items()):
        if role not in MINUTES_ROLES:
            errors.append(f"Unknown Minutes role: {role}.")
            continue
        column = by_id.get(column_id)
        if column is None:
            errors.append(f"The {role} column is not on this table.")
            continue
        if column.get("archived"):
            errors.append(f"The {role} column is archived.")
        if str(column.get("type")) not in ROLE_TYPES[role]:
            errors.append(
                f"The {role} role needs a {' or '.join(ROLE_TYPES[role])} column; "
                f"{column.get('label')} is {column.get('type')}."
            )
        if column_id in seen:
            errors.append(
                f"One column cannot hold both {seen[column_id]} and {role}."
            )
        seen[column_id] = role
    return errors


SAMPLE_MINUTES: dict[str, str] = {
    "title": "Weekly planning",
    "date": "2026-01-05",
    "attendees": "ann@example.test, ben@example.test",
    "speakers": "Speaker 1, Speaker 2",
    "transcript": "[00:00] Speaker 1: We agreed the plan.",
    "summary": "Agreed the plan.",
    "actions": "Book the venue — Speaker 2 (due Monday)",
}
"""Synthetic values a mapping preview files, so an author sees the shape."""


def mapping_preview(mapping: dict[str, str]) -> dict[str, str]:
    """The cells a preview writes, by column id, from the synthetic sample."""
    return {
        mapping[role]: value
        for role, value in SAMPLE_MINUTES.items()
        if role in mapping
    }
