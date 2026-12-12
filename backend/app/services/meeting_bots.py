"""The meeting bot: opt a meeting in, join it, import its recording (#457).

Slice 3. Three switches stand between a calendar and a recording bot, all
off by default: the organization's Meetings switch (slice 1), its bot
switch with a provider account configured by vault reference, and the
meeting owner's per-meeting opt-in with the same consent attestation an
upload carries. Nothing joins a meeting nobody opted in.

The bot joins under a display name that says it records and posts the
notice in chat when admitted. Its recording lands in slice 2's pipeline as
a `meeting_recordings` row with `source="bot"`, so transcription (the
organization's speech-to-text pair), minutes, retention and deletion are
the ones already built. The provider recording id is the import's
idempotency key: a webhook delivered twice imports once.
"""

import asyncio
import hashlib
import logging
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.config import settings
from app.core.exceptions import (
    AuthorizationError,
    BadRequestError,
    ConfigurationError,
    ConflictError,
    NotFoundError,
)
from app.core.permissions import AuthContext, Perm, Scope
from app.db.models.meeting import (
    BOT_TERMINAL_STATUSES,
    CONSENT_VERSION,
    MeetingBot,
    MeetingConsentRecord,
    MeetingRecording,
)
from app.db.models.organization import Organization
from app.db.session import get_worker_db_context
from app.repositories import meeting_repo
from app.schemas.meeting import (
    BotSettingsRead,
    BotSettingsUpdate,
    ConsentRecordList,
    ConsentRecordRead,
    MeetingBotRead,
    MeetingNoticeRead,
    OptOutRead,
)
from app.services import speech_to_text
from app.services.background_jobs import enqueue
from app.services.file_storage import get_file_storage
from app.services.meeting_bot_provider import (
    RECALL_REGIONS,
    BotJoinRequest,
    BotRecordingFile,
    BotProviderError,
    FakeProvider,
    MeetingBotProvider,
    RecallProvider,
    parse_bot_event,
    verify_webhook_signature,
)
from app.services.meeting_consent import (
    attendee_hash,
    normalize_email,
    opt_out_action,
    render_notice,
    template_errors,
    template_fingerprint,
)
from app.services.meeting_recordings import (
    ACCEPTED_TYPES,
    CONSENT_REQUIRED,
    MEETINGS_OFF,
    NOT_CONFIGURED,
    MeetingRecordingService,
    accepted_type,
    exclude_recording,
)
from app.services.organization_secret import OrganizationSecretService
from app.worker.jobs import (
    IMPORT_MEETING_BOT_RECORDING,
    TRANSCRIBE_MEETING_RECORDING,
    MeetingBotJob,
    MeetingRecordingJob,
)

logger = logging.getLogger(__name__)

DEFAULT_BOT_NAME = "AgenticOS Notetaker (recording)"
JOIN_LEAD = timedelta(minutes=2)
"""The bot is sent two minutes before the meeting starts."""

BOT_OFF = "The meeting bot is off for this organization."
BOT_NOT_CONFIGURED = (
    "The meeting bot is not set up for this organization. An Owner or Admin "
    "names the provider account's keys under Meetings."
)
PROVIDER_PURPOSE = "recall"
"""Vault purpose for both provider keys: a key is only sent where it belongs."""


def bot_display_name(organization: Organization) -> str:
    """What participants see in the participant list; it says it records."""
    name = (organization.meeting_bot_name or "").strip()
    if not name:
        return DEFAULT_BOT_NAME
    if "record" not in name.lower():
        return f"{name} (recording)"
    return name


def bot_notice(bot_name: str) -> str:
    return render_notice(
        "",
        channel="chat",
        bot_name=bot_name,
        organization="",
        meeting_title="",
        starts_at=None,
        organizer="",
        retention_days=30,
    )


def meeting_notices(
    organization: Organization,
    *,
    meeting_title: str = "",
    starts_at: datetime | None = None,
    organizer: str = "",
) -> tuple[str, str, str]:
    """(bot name, chat notice, email notice) as participants read them."""
    name = bot_display_name(organization)
    common = {
        "bot_name": name,
        "organization": getattr(organization, "name", "") or "this organization",
        "meeting_title": meeting_title,
        "starts_at": starts_at,
        "organizer": organizer,
        "retention_days": organization.meeting_recording_retention_days,
    }
    return (
        name,
        render_notice(
            getattr(organization, "meeting_notice_chat_template", "") or "",
            channel="chat",
            **common,
        ),
        render_notice(
            getattr(organization, "meeting_notice_email_template", "") or "",
            channel="email",
            **common,
        ),
    )


def webhook_path(organization_id: UUID) -> str:
    return f"/api/v1/meetings/bot-webhook/{organization_id}"


class MeetingBotService:
    """Bot settings, per-meeting opt-in and the owner's bot list."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def _organization(self, ctx: AuthContext) -> Organization:
        organization = await meeting_repo.get_organization(self.db, ctx.organization_id)
        if organization is None:
            raise NotFoundError(message="Organization not found")
        return organization

    async def _configured(self, organization: Organization) -> bool:
        if organization.meeting_bot_provider == "fake":
            return settings.MEETING_BOT_FAKE_ENABLED
        if organization.meeting_bot_region not in RECALL_REGIONS:
            return False
        secrets = OrganizationSecretService(self.db)
        for secret_id in (
            organization.meeting_bot_api_key_secret_id,
            organization.meeting_bot_webhook_secret_id,
        ):
            if secret_id is None:
                return False
            if (
                await secrets.usable_api_key(
                    organization.id, secret_id, purpose=PROVIDER_PURPOSE
                )
                is None
            ):
                return False
        return True

    async def settings(self, ctx: AuthContext) -> BotSettingsRead:
        organization = await self._organization(ctx)
        return BotSettingsRead(
            meetings_enabled=organization.meetings_enabled,
            bot_enabled=organization.meeting_bot_enabled,
            provider=organization.meeting_bot_provider,
            region=organization.meeting_bot_region,
            bot_name=organization.meeting_bot_name,
            api_key_secret_id=organization.meeting_bot_api_key_secret_id,
            webhook_secret_id=organization.meeting_bot_webhook_secret_id,
            configured=await self._configured(organization),
            webhook_path=webhook_path(organization.id),
            notice_chat_template=getattr(
                organization, "meeting_notice_chat_template", ""
            ),
            notice_email_template=getattr(
                organization, "meeting_notice_email_template", ""
            ),
            notice_chat_preview=meeting_notices(
                organization, meeting_title="Weekly planning"
            )[1],
            notice_email_preview=meeting_notices(
                organization, meeting_title="Weekly planning"
            )[2],
        )

    async def update_settings(
        self, ctx: AuthContext, data: BotSettingsUpdate
    ) -> BotSettingsRead:
        """Set the provider account by vault reference. Owner/Admin only."""
        if ctx.permissions.get(Perm.ORG_SETTINGS, Scope.NONE) is Scope.NONE:
            raise AuthorizationError(
                message="Only an Owner or Admin can change meeting bot settings."
            )
        organization = await self._organization(ctx)
        provider = data.provider if data.provider is not None else organization.meeting_bot_provider
        region = data.region if data.region is not None else organization.meeting_bot_region
        if provider not in ("recall", "fake"):
            raise BadRequestError(
                message="The meeting bot provider is recall or fake.",
                details={"reason": "invalid_provider"},
            )
        if provider == "fake" and not settings.MEETING_BOT_FAKE_ENABLED:
            raise BadRequestError(
                message="The fake meeting bot provider is not enabled on this deployment.",
                details={"reason": "fake_disabled"},
            )
        if provider == "recall" and region not in RECALL_REGIONS:
            raise BadRequestError(
                message=f"The Recall region is one of {', '.join(RECALL_REGIONS)}.",
                details={"reason": "invalid_region"},
            )
        api_key_secret_id = organization.meeting_bot_api_key_secret_id
        webhook_secret_id = organization.meeting_bot_webhook_secret_id
        if "api_key_secret_id" in data.model_fields_set:
            api_key_secret_id = data.api_key_secret_id
        if "webhook_secret_id" in data.model_fields_set:
            webhook_secret_id = data.webhook_secret_id
        if provider == "recall":
            secrets = OrganizationSecretService(self.db)
            for secret_id in (api_key_secret_id, webhook_secret_id):
                if secret_id is not None and (
                    await secrets.usable_api_key(
                        organization.id, secret_id, purpose=PROVIDER_PURPOSE
                    )
                    is None
                ):
                    raise BadRequestError(
                        message=(
                            "Name an organization-visible API key secret whose "
                            "purpose is recall."
                        ),
                        details={"reason": "invalid_secret"},
                    )
        chat_template = (
            data.notice_chat_template.strip()
            if data.notice_chat_template is not None
            else getattr(organization, "meeting_notice_chat_template", "")
        )
        email_template = (
            data.notice_email_template.strip()
            if data.notice_email_template is not None
            else getattr(organization, "meeting_notice_email_template", "")
        )
        for template, channel in ((chat_template, "chat"), (email_template, "email")):
            if template:
                errors = template_errors(template, channel=channel)
                if errors:
                    raise BadRequestError(
                        message=errors[0], details={"reason": "invalid_notice"}
                    )
        await meeting_repo.set_bot_settings(
            self.db,
            organization,
            bot_enabled=(
                data.bot_enabled
                if data.bot_enabled is not None
                else organization.meeting_bot_enabled
            ),
            provider=provider,
            region=region,
            bot_name=(
                (data.bot_name or "").strip()[:255]
                if data.bot_name is not None
                else organization.meeting_bot_name
            ),
            api_key_secret_id=api_key_secret_id,
            webhook_secret_id=webhook_secret_id,
            notice_chat_template=chat_template,
            notice_email_template=email_template,
        )
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action="meeting.bot_settings_updated",
            target_type="organization",
            target_id=str(ctx.organization_id),
            details={
                "bot_enabled": organization.meeting_bot_enabled,
                "provider": provider,
                "region": region,
                "api_key_named": api_key_secret_id is not None,
                "webhook_secret_named": webhook_secret_id is not None,
                "notice_customized": bool(chat_template or email_template),
            },
        )
        return await self.settings(ctx)

    async def opt_in(
        self, ctx: AuthContext, meeting_id: UUID, *, consent_attested: bool
    ) -> MeetingBotRead:
        """Send the bot to one of the caller's meetings, attesting consent."""
        if not consent_attested:
            raise BadRequestError(message=CONSENT_REQUIRED, details={"reason": "consent"})
        organization = await self._organization(ctx)
        if not organization.meetings_enabled:
            raise BadRequestError(message=MEETINGS_OFF, details={"reason": "meetings_off"})
        if not organization.meeting_bot_enabled:
            raise BadRequestError(message=BOT_OFF, details={"reason": "bot_off"})
        if not await self._configured(organization):
            raise ConfigurationError(
                message=BOT_NOT_CONFIGURED, details={"reason": "not_configured"}
            )
        if await MeetingRecordingService(self.db)._resolved(organization) is None:
            raise ConfigurationError(message=NOT_CONFIGURED, details={"reason": "not_configured"})
        meeting = await meeting_repo.get_meeting(
            self.db,
            organization_id=ctx.organization_id,
            user_id=ctx.subject_id,
            meeting_id=meeting_id,
        )
        if meeting is None:
            raise NotFoundError(message="Meeting not found")
        if meeting.status != "scheduled" or not meeting.join_url.startswith("https://"):
            raise BadRequestError(
                message="This meeting has no join link the bot can use.",
                details={"reason": "no_join_url"},
            )
        if await meeting_repo.active_opt_out_hashes(
            self.db, organization_id=ctx.organization_id, meeting_id=meeting.id
        ):
            raise BadRequestError(
                message="An attendee opted out of recording this meeting.",
                details={"reason": "opted_out"},
            )
        now = datetime.now(UTC)
        if meeting.ends_at is not None and meeting.ends_at <= now:
            raise BadRequestError(
                message="This meeting has already ended.", details={"reason": "ended"}
            )
        name, chat_notice, email_notice = meeting_notices(
            organization,
            meeting_title=meeting.subject,
            starts_at=meeting.starts_at,
            organizer=getattr(meeting, "organizer", ""),
        )
        bot = await meeting_repo.get_bot_for_meeting(
            self.db,
            organization_id=ctx.organization_id,
            user_id=ctx.subject_id,
            meeting_id=meeting_id,
        )
        if bot is not None and bot.status not in BOT_TERMINAL_STATUSES:
            raise ConflictError(
                message="A bot is already set for this meeting.",
                details={"reason": "already_set"},
            )
        values = {
            "provider": organization.meeting_bot_provider,
            "provider_bot_id": None,
            "provider_recording_id": None,
            "status": "scheduled",
            "title": meeting.subject[:512],
            "bot_name": name,
            "notice": chat_notice,
            "notice_email": email_notice,
            "opt_out_at": None,
            "join_at": max(meeting.starts_at - JOIN_LEAD, now),
            "consent_attested_by": ctx.subject_id,
            "consent_attested_at": now,
            "consent_version": CONSENT_VERSION,
            "recording_id": None,
            "error_reason": None,
            "last_event_at": None,
            "created_by_api_key_id": ctx.api_key_id,
        }
        if bot is None:
            bot = await meeting_repo.add_bot(
                self.db,
                MeetingBot(
                    organization_id=ctx.organization_id,
                    user_id=ctx.subject_id,
                    meeting_id=meeting.id,
                    **values,
                ),
            )
        else:
            # A cancelled or failed bot opted in again is the same row, reset:
            # one bot per meeting, and its history is the audit trail's.
            bot = await meeting_repo.update_bot(self.db, bot, **values)
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action="meeting.bot_opted_in",
            target_type="meeting_bot",
            target_id=str(bot.id),
            details={"provider": bot.provider, "consent_version": CONSENT_VERSION},
        )
        for kind, channel, template in (
            ("attestation", "bot", ""),
            ("notice", "email", getattr(organization, "meeting_notice_email_template", "")),
            ("notice", "chat", getattr(organization, "meeting_notice_chat_template", "")),
        ):
            await meeting_repo.add_consent_record(
                self.db,
                MeetingConsentRecord(
                    organization_id=ctx.organization_id,
                    meeting_id=meeting.id,
                    bot_id=bot.id,
                    kind=kind,
                    channel=channel,
                    actor_user_id=ctx.subject_id,
                    consent_version=CONSENT_VERSION,
                    template_fingerprint=(
                        template_fingerprint(template or "", channel=channel)
                        if kind == "notice"
                        else ""
                    ),
                    details={"state": "prepared" if kind == "notice" else "attested"},
                ),
            )
        return MeetingBotRead.model_validate(bot)

    async def cancel(self, ctx: AuthContext, bot_id: UUID) -> MeetingBotRead:
        """Call the bot off. Before it joins nothing is sent anywhere."""
        bot = await meeting_repo.get_bot(
            self.db, organization_id=ctx.organization_id, bot_id=bot_id, user_id=ctx.subject_id
        )
        if bot is None:
            raise NotFoundError(message="Meeting bot not found")
        if bot.status in BOT_TERMINAL_STATUSES:
            return MeetingBotRead.model_validate(bot)
        if bot.provider_bot_id:
            organization = await self._organization(ctx)
            try:
                provider = await _provider_for(self.db, organization)
                await provider.cancel_bot(bot.provider_bot_id)
            except BotProviderError:
                # The row still cancels here; a bot that cannot be told to
                # leave leaves on its own when the meeting ends.
                logger.warning("meeting_bot_cancel_unreachable", extra={"bot_id": str(bot.id)})
        bot = await meeting_repo.update_bot(self.db, bot, status="cancelled")
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action="meeting.bot_cancelled",
            target_type="meeting_bot",
            target_id=str(bot.id),
            details={"provider": bot.provider},
        )
        return MeetingBotRead.model_validate(bot)

    async def list_mine(self, ctx: AuthContext) -> list[MeetingBotRead]:
        rows = await meeting_repo.list_bots(
            self.db, organization_id=ctx.organization_id, user_id=ctx.subject_id
        )
        return [MeetingBotRead.model_validate(row) for row in rows]

    async def notice(self, ctx: AuthContext, meeting_id: UUID) -> MeetingNoticeRead:
        """The notice for one of the caller's meetings, ready to send."""
        organization = await self._organization(ctx)
        meeting = await meeting_repo.get_meeting(
            self.db,
            organization_id=ctx.organization_id,
            user_id=ctx.subject_id,
            meeting_id=meeting_id,
        )
        if meeting is None:
            raise NotFoundError(message="Meeting not found")
        name, chat, email = meeting_notices(
            organization,
            meeting_title=meeting.subject,
            starts_at=meeting.starts_at,
            organizer=getattr(meeting, "organizer", ""),
        )
        return MeetingNoticeRead(bot_name=name, chat_notice=chat, email_notice=email)

    async def consent_records(self, ctx: AuthContext) -> ConsentRecordList:
        """The organization's consent facts. Owner/Admin only."""
        if ctx.permissions.get(Perm.ORG_SETTINGS, Scope.NONE) is Scope.NONE:
            raise AuthorizationError(
                message="Only an Owner or Admin can read consent records."
            )
        rows = await meeting_repo.list_consent_records(
            self.db, organization_id=ctx.organization_id
        )
        items = [ConsentRecordRead.model_validate(row) for row in rows]
        return ConsentRecordList(items=items, total=len(items))

    async def _attendee_meeting(self, ctx: AuthContext, meeting_id: UUID):
        """A meeting the caller owns, organizes or attends, else not found."""
        meeting = await meeting_repo.get_meeting_in_org(
            self.db, organization_id=ctx.organization_id, meeting_id=meeting_id
        )
        if meeting is None:
            raise NotFoundError(message="Meeting not found")
        email = await meeting_repo.get_user_email(self.db, ctx.subject_id)
        people = {
            normalize_email(item)
            for item in [getattr(meeting, "organizer", ""), *(meeting.attendees or [])]
            if item
        }
        if meeting.user_id != ctx.subject_id and normalize_email(email) not in people:
            raise NotFoundError(message="Meeting not found")
        return meeting, email

    async def opt_out(self, ctx: AuthContext, meeting_id: UUID) -> OptOutRead:
        """An attendee opts out: bot off or out, recording excluded.

        Before joining the bot is cancelled and nothing is sent. In the
        meeting it is told to leave and a recording delivered later is
        excluded at the webhook/import, never transcribed. A recording
        that already exists has its content deleted (legal hold
        quarantines it instead). The opt-out blocks re-opt-in and
        linked uploads until the same attendee withdraws it.
        """
        meeting, email = await self._attendee_meeting(ctx, meeting_id)
        bot = await meeting_repo.get_bot_for_meeting_in_org(
            self.db, organization_id=ctx.organization_id, meeting_id=meeting_id
        )
        recordings = await meeting_repo.list_recordings_for_meeting(
            self.db, organization_id=ctx.organization_id, meeting_id=meeting_id
        )
        action = opt_out_action(
            bot_status=bot.status if bot else None,
            has_recording=bool(recordings) or bool(bot and bot.recording_id),
        )
        await meeting_repo.add_consent_record(
            self.db,
            MeetingConsentRecord(
                organization_id=ctx.organization_id,
                meeting_id=meeting.id,
                bot_id=bot.id if bot else None,
                recording_id=recordings[0].id if recordings else None,
                kind="opt_out",
                channel="console",
                actor_user_id=ctx.subject_id,
                attendee_hash=attendee_hash(email) if email else None,
                consent_version=CONSENT_VERSION,
                details={"action": action},
            ),
        )
        excluded = False
        if bot is not None and bot.status not in BOT_TERMINAL_STATUSES:
            if bot.provider_bot_id:
                organization = await self._organization(ctx)
                try:
                    provider = await _provider_for(self.db, organization)
                    await provider.cancel_bot(bot.provider_bot_id)
                except BotProviderError:
                    logger.warning(
                        "meeting_bot_opt_out_unreachable", extra={"bot_id": str(bot.id)}
                    )
            bot = await meeting_repo.update_bot(
                self.db, bot, status="cancelled", opt_out_at=datetime.now(UTC)
            )
        elif bot is not None and getattr(bot, "opt_out_at", None) is None:
            bot = await meeting_repo.update_bot(
                self.db, bot, opt_out_at=datetime.now(UTC)
            )
        for recording in recordings:
            if recording.status != "excluded":
                excluded = (
                    await exclude_recording(
                        self.db, recording, actor_user_id=ctx.subject_id
                    )
                    or excluded
                )
            else:
                excluded = True
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action="meeting.opted_out",
            target_type="meeting",
            target_id=str(meeting.id),
            details={"action": action, "recording_excluded": excluded},
        )
        return OptOutRead(
            action=action,
            bot_status=bot.status if bot else None,
            recording_excluded=excluded,
        )

    async def withdraw_opt_out(
        self, ctx: AuthContext, meeting_id: UUID
    ) -> OptOutRead:
        """The same attendee withdraws their opt-out; capture may resume.

        Content already deleted stays deleted; this only lifts the
        block on a future bot or upload for the meeting.
        """
        meeting, email = await self._attendee_meeting(ctx, meeting_id)
        await meeting_repo.add_consent_record(
            self.db,
            MeetingConsentRecord(
                organization_id=ctx.organization_id,
                meeting_id=meeting.id,
                kind="opt_out_withdrawn",
                channel="console",
                actor_user_id=ctx.subject_id,
                attendee_hash=attendee_hash(email) if email else None,
                consent_version=CONSENT_VERSION,
                details={},
            ),
        )
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action="meeting.opt_out_withdrawn",
            target_type="meeting",
            target_id=str(meeting.id),
            details={},
        )
        return OptOutRead(action="record_only")



async def _provider_for(db: AsyncSession, organization: Organization) -> MeetingBotProvider:
    """The organization's provider, its key unsealed for this one use."""
    if organization.meeting_bot_provider == "fake":
        if not settings.MEETING_BOT_FAKE_ENABLED:
            raise BotProviderError(
                "provider_error", "The fake meeting bot provider is not enabled here."
            )
        return FakeProvider()
    secret_id = organization.meeting_bot_api_key_secret_id
    api_key = (
        await OrganizationSecretService(db).api_key(
            organization.id, secret_id, purpose=PROVIDER_PURPOSE
        )
        if secret_id is not None
        else None
    )
    if not api_key:
        raise BotProviderError("provider_error", BOT_NOT_CONFIGURED)
    return RecallProvider(api_key=api_key, region=organization.meeting_bot_region)


async def sweep_due_bots() -> int:
    """Send every bot whose join time has come. Returns how many were sent."""
    async with get_worker_db_context() as db:
        due = await meeting_repo.list_due_bots(db, now=datetime.now(UTC))
        due_ids = [(bot.id, bot.organization_id) for bot in due]
    sent = 0
    for bot_id, organization_id in due_ids:
        if await _send_bot(bot_id, organization_id):
            sent += 1
    return sent


async def _send_bot(bot_id: UUID, organization_id: UUID) -> bool:
    async with get_worker_db_context() as db:
        bot = await meeting_repo.get_bot(db, organization_id=organization_id, bot_id=bot_id)
        if bot is None or bot.status != "scheduled":
            return False
        organization = await meeting_repo.get_organization(db, organization_id)
        meeting = (
            await meeting_repo.get_meeting(
                db,
                organization_id=organization_id,
                user_id=bot.user_id,
                meeting_id=bot.meeting_id,
            )
            if bot.meeting_id is not None
            else None
        )
        if (
            organization is None
            or not organization.meetings_enabled
            or not organization.meeting_bot_enabled
            or meeting is None
            or getattr(bot, "opt_out_at", None) is not None
            or meeting.status != "scheduled"
            or not meeting.join_url.startswith("https://")
            or (meeting.ends_at is not None and meeting.ends_at <= datetime.now(UTC))
        ):
            await meeting_repo.update_bot(
                db,
                bot,
                status="cancelled",
                error_reason="The meeting or the bot switch changed before the bot joined.",
            )
            return False
        request = BotJoinRequest(
            meeting_url=meeting.join_url,
            bot_name=bot.bot_name,
            notice=bot.notice,
            join_at=max(meeting.starts_at, datetime.now(UTC)),
            metadata={"meeting_bot_id": str(bot.id), "organization_id": str(organization_id)},
        )
        try:
            provider = await _provider_for(db, organization)
            result = await provider.create_bot(request)
        except BotProviderError as exc:
            await meeting_repo.update_bot(
                db, bot, status=exc.failure, error_reason=exc.message
            )
            return False
        await meeting_repo.update_bot(
            db, bot, status="joining", provider_bot_id=result.provider_bot_id
        )
        return True


async def handle_webhook(
    organization_id: UUID, *, headers: dict[str, str], body: bytes
) -> bool:
    """One provider webhook, believed only after its signature holds.

    Returns False for a bad signature or an organization with no webhook
    secret named; the route answers 403 either way and reads nothing.
    Unknown bots and duplicate deliveries are acknowledged and change
    nothing, so the provider stops retrying them.
    """
    import json

    async with get_worker_db_context() as db:
        organization = await meeting_repo.get_organization(db, organization_id)
        if organization is None or organization.meeting_bot_webhook_secret_id is None:
            if organization is not None and organization.meeting_bot_provider == "fake":
                secret = _fake_webhook_secret(organization)
            else:
                return False
        else:
            secret = await OrganizationSecretService(db).api_key(
                organization_id,
                organization.meeting_bot_webhook_secret_id,
                purpose=PROVIDER_PURPOSE,
            )
        if not secret or not verify_webhook_signature(
            secret,
            message_id=headers.get("svix-id", ""),
            timestamp=headers.get("svix-timestamp", ""),
            signature=headers.get("svix-signature", ""),
            body=body,
        ):
            return False
        try:
            payload = json.loads(body)
        except ValueError:
            return True
        if not isinstance(payload, dict):
            return True
        event = parse_bot_event(payload)
        if not event.provider_bot_id or event.kind == "ignored":
            return True
        bot = await meeting_repo.get_bot_by_provider_id(
            db,
            organization_id=organization_id,
            provider=organization.meeting_bot_provider,
            provider_bot_id=event.provider_bot_id,
        )
        if bot is None:
            return True
        now = datetime.now(UTC)
        if event.kind == "recording_ready":
            if getattr(bot, "opt_out_at", None) is not None:
                # Opted out while recording: the provider file is never
                # imported, transcribed or filed.
                await meeting_repo.update_bot(
                    db, bot, status="cancelled", last_event_at=now
                )
                await record_audit(
                    db,
                    actor_user_id=None,
                    organization_id=organization_id,
                    action="meeting.bot_recording_excluded",
                    target_type="meeting_bot",
                    target_id=str(bot.id),
                    details={"reason": "opted_out"},
                )
                return True
            if bot.status in ("importing", "done", "cancelled"):
                return True
            await meeting_repo.update_bot(
                db,
                bot,
                status="importing",
                provider_recording_id=event.provider_recording_id or bot.provider_recording_id,
                error_reason=None,
                last_event_at=now,
            )
            await enqueue(
                db,
                IMPORT_MEETING_BOT_RECORDING,
                MeetingBotJob(bot_id=bot.id, organization_id=organization_id),
                organization_id=organization_id,
                dedupe_key=f"import-meeting-bot-recording:{bot.id}",
                dedupe_active=True,
            )
            return True
        if bot.status in BOT_TERMINAL_STATUSES or bot.status == "importing":
            return True
        if event.kind in ("join_failed", "waiting_room_timeout", "provider_error"):
            await meeting_repo.update_bot(
                db,
                bot,
                status=event.kind,
                error_reason=_failure_reason(event.kind, event.reason),
                last_event_at=now,
            )
            return True
        if event.kind == "cancelled":
            await meeting_repo.update_bot(db, bot, status="cancelled", last_event_at=now)
            return True
        await meeting_repo.update_bot(db, bot, status=event.kind, last_event_at=now)
        if event.kind == "recording":
            # Admitted: the notice goes in chat, where participants can act
            # on it. Best effort - the display name already says it records.
            try:
                provider = await _provider_for(db, organization)
                await provider.send_notice(event.provider_bot_id, bot.notice)
                await meeting_repo.add_consent_record(
                    db,
                    MeetingConsentRecord(
                        organization_id=organization_id,
                        meeting_id=bot.meeting_id,
                        bot_id=bot.id,
                        kind="notice",
                        channel="chat",
                        consent_version=bot.consent_version,
                        template_fingerprint=template_fingerprint(
                            getattr(organization, "meeting_notice_chat_template", "")
                            or "",
                            channel="chat",
                        ),
                        details={"state": "sent"},
                    ),
                )
                await record_audit(
                    db,
                    actor_user_id=None,
                    organization_id=organization_id,
                    action="meeting.bot_notice_sent",
                    target_type="meeting_bot",
                    target_id=str(bot.id),
                    details={},
                )
            except BotProviderError:
                logger.warning(
                    "meeting_bot_notice_failed", extra={"bot_id": str(bot.id)}
                )
        return True


def _fake_webhook_secret(organization: Organization) -> str | None:
    """The fake provider's webhook secret, when no vault secret is named.

    Proof only, and only while the deployment enables the fake provider:
    the secret is derived from the organization id, which is in the webhook
    path, so it proves the signature shape and nothing about trust.
    """
    if not settings.MEETING_BOT_FAKE_ENABLED:
        return None
    import base64

    digest = hashlib.sha256(f"fake-meeting-bot:{organization.id}".encode()).digest()
    return "whsec_" + base64.b64encode(digest).decode()


def _failure_reason(kind: str, reason: str | None) -> str:
    base = {
        "join_failed": "The bot could not join the meeting.",
        "waiting_room_timeout": "The bot waited in the waiting room and was not admitted.",
        "provider_error": "The meeting bot provider reported an error.",
    }[kind]
    return f"{base} ({reason})" if reason else base


async def import_recording(bot_id: UUID, organization_id: UUID) -> None:
    """Fetch the bot's recording into slice 2's pipeline. Never raises."""
    try:
        await _import_recording(bot_id, organization_id)
    except BotProviderError as exc:
        await _fail_bot(bot_id, organization_id, exc.message)
    except Exception:
        logger.exception("meeting_bot_import_failed", extra={"bot_id": str(bot_id)})
        await _fail_bot(
            bot_id,
            organization_id,
            "The recording could not be imported. It stays with the provider; "
            "the next recording webhook retries the import.",
        )


async def _fail_bot(bot_id: UUID, organization_id: UUID, reason: str) -> None:
    async with get_worker_db_context() as db:
        bot = await meeting_repo.get_bot(db, organization_id=organization_id, bot_id=bot_id)
        if bot is not None and bot.status == "importing":
            await meeting_repo.update_bot(db, bot, status="provider_error", error_reason=reason)


async def _import_recording(bot_id: UUID, organization_id: UUID) -> None:
    async with get_worker_db_context() as db:
        bot = await meeting_repo.get_bot(db, organization_id=organization_id, bot_id=bot_id)
        if bot is None or bot.status != "importing" or not bot.provider_bot_id:
            return
        if getattr(bot, "opt_out_at", None) is not None:
            await meeting_repo.update_bot(db, bot, status="cancelled")
            return
        organization = await meeting_repo.get_organization(db, organization_id)
        if organization is None:
            return
        provider_recording_id = bot.provider_recording_id or bot.provider_bot_id
        existing = await meeting_repo.get_recording_by_provider_id(
            db, provider_recording_id=provider_recording_id
        )
        if existing is not None:
            await meeting_repo.update_bot(
                db, bot, status="done", recording_id=existing.id, error_reason=None
            )
            return
        resolved = await MeetingRecordingService(db)._resolved(organization)
        if resolved is None:
            raise BotProviderError("provider_error", NOT_CONFIGURED)
        provider = await _provider_for(db, organization)
        snapshot = _BotSnapshot(
            user_id=bot.user_id,
            meeting_id=bot.meeting_id,
            title=bot.title,
            join_at=bot.join_at,
            consent_attested_by=bot.consent_attested_by,
            consent_attested_at=bot.consent_attested_at,
            consent_version=bot.consent_version,
            created_by_api_key_id=bot.created_by_api_key_id,
            provider_bot_id=bot.provider_bot_id,
            retention_days=organization.meeting_recording_retention_days,
            transcript_retention_days=getattr(
                organization, "meeting_transcript_retention_days", None
            ),
            minutes_retention_days=getattr(
                organization, "meeting_minutes_retention_days", None
            ),
            visibility=getattr(organization, "meeting_recording_visibility", "owner"),
            attendee_emails=[],
            provider=resolved.provider,
            model=resolved.model,
        )

    if snapshot.meeting_id is not None:
        async with get_worker_db_context() as db:
            meeting = await meeting_repo.get_meeting_in_org(
                db, organization_id=organization_id, meeting_id=snapshot.meeting_id
            )
            if meeting is not None:
                snapshot = _BotSnapshot(
                    **{
                        **snapshot.__dict__,
                        "attendee_emails": sorted(
                            {
                                normalize_email(email)
                                for email in [
                                    getattr(meeting, "organizer", ""),
                                    *(meeting.attendees or []),
                                ]
                                if "@" in email
                            }
                        ),
                    }
                )
    recording_file = await provider.fetch_recording(snapshot.provider_bot_id)
    limit = settings.MEETING_MAX_UPLOAD_SIZE_MB * 1024 * 1024
    staged = await _stage_chunks(recording_file, limit=limit)
    try:
        mime_type = accepted_type(recording_file.mime_type, recording_file.filename, staged[2])
        if mime_type is None:
            raise BotProviderError(
                "provider_error", "The provider's recording is not a format transcription reads."
            )
        recording_id = uuid4()
        storage_path = (
            f"meeting-recordings/{organization_id}/{recording_id}.{ACCEPTED_TYPES[mime_type]}"
        )
        with staged[0].open("rb") as stream:
            await get_file_storage().save_stream_at(storage_path, stream)
        now = datetime.now(UTC)
        recording = MeetingRecording(
            id=recording_id,
            organization_id=organization_id,
            user_id=snapshot.user_id,
            meeting_id=snapshot.meeting_id,
            title=snapshot.title[:512],
            meeting_at=snapshot.join_at,
            filename=Path(recording_file.filename).name[:512] or "meeting",
            mime_type=mime_type,
            size_bytes=staged[1],
            duration_seconds=None,
            storage_path=storage_path,
            sha256=staged[3],
            status="uploaded",
            consent_attested_by=snapshot.consent_attested_by,
            consent_attested_at=snapshot.consent_attested_at,
            consent_version=snapshot.consent_version,
            provider=snapshot.provider,
            model=snapshot.model,
            diarized=speech_to_text.diarizes(snapshot.provider, snapshot.model),
            retention_delete_after=now + timedelta(days=snapshot.retention_days),
            visibility=snapshot.visibility,
            attendee_emails=snapshot.attendee_emails,
            shared_user_ids=[],
            transcript_delete_after=(
                now + timedelta(days=snapshot.transcript_retention_days)
                if snapshot.transcript_retention_days
                else None
            ),
            minutes_delete_after=(
                now + timedelta(days=snapshot.minutes_retention_days)
                if snapshot.minutes_retention_days
                else None
            ),
            created_by_api_key_id=snapshot.created_by_api_key_id,
            source="bot",
            provider_recording_id=provider_recording_id,
        )
        try:
            async with get_worker_db_context() as db:
                bot = await meeting_repo.get_bot(
                    db, organization_id=organization_id, bot_id=bot_id
                )
                if (
                    bot is None
                    or bot.status != "importing"
                    or getattr(bot, "opt_out_at", None) is not None
                ):
                    await get_file_storage().delete(storage_path)
                    return
                existing = await meeting_repo.get_recording_by_provider_id(
                    db, provider_recording_id=provider_recording_id
                )
                if existing is not None:
                    await get_file_storage().delete(storage_path)
                    await meeting_repo.update_bot(
                        db, bot, status="done", recording_id=existing.id, error_reason=None
                    )
                    return
                await meeting_repo.add_recording(db, recording)
                await record_audit(
                    db,
                    actor_user_id=None,
                    organization_id=organization_id,
                    action="meeting.bot_recording_imported",
                    target_type="meeting_recording",
                    target_id=str(recording.id),
                    details={
                        "mime_type": mime_type,
                        "size_bytes": staged[1],
                        "provider": snapshot.provider,
                        "model": snapshot.model,
                    },
                )
                await enqueue(
                    db,
                    TRANSCRIBE_MEETING_RECORDING,
                    MeetingRecordingJob(
                        recording_id=recording.id, organization_id=organization_id
                    ),
                    organization_id=organization_id,
                    dedupe_key=f"transcribe-meeting-recording:{recording.id}",
                    dedupe_active=True,
                )
                await meeting_repo.update_bot(
                    db, bot, status="done", recording_id=recording.id, error_reason=None
                )
        except BaseException:
            await get_file_storage().delete(storage_path)
            raise
    finally:
        staged[0].unlink(missing_ok=True)


@dataclass(frozen=True)
class _BotSnapshot:
    user_id: UUID
    meeting_id: UUID | None
    title: str
    join_at: datetime
    consent_attested_by: UUID
    consent_attested_at: datetime
    consent_version: str
    created_by_api_key_id: UUID | None
    provider_bot_id: str
    retention_days: int
    transcript_retention_days: int | None
    minutes_retention_days: int | None
    visibility: str
    attendee_emails: list[str]
    provider: str
    model: str


async def _stage_chunks(
    recording_file: BotRecordingFile, *, limit: int
) -> tuple[Path, int, bytes, str]:
    """Stream the provider file to a temp file, hashing and bounding it."""
    descriptor, name = tempfile.mkstemp(prefix="meeting-bot-recording-")
    path = Path(name)
    digest = hashlib.sha256()
    size = 0
    head = b""
    try:
        with os.fdopen(descriptor, "wb") as out:
            async for chunk in recording_file.chunks:
                size += len(chunk)
                if size > limit:
                    raise BotProviderError(
                        "provider_error",
                        f"The recording is larger than {settings.MEETING_MAX_UPLOAD_SIZE_MB} MiB.",
                    )
                if len(head) < 4096:
                    head += chunk[: 4096 - len(head)]
                digest.update(chunk)
                await asyncio.to_thread(out.write, chunk)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    if size == 0:
        path.unlink(missing_ok=True)
        raise BotProviderError("provider_error", "The provider's recording is empty.")
    return path, size, head, digest.hexdigest()


async def settle_lost_bot(job: MeetingBotJob, reason: str) -> None:
    """An import whose job ended for good without its handler ending it."""
    await _fail_bot(job.bot_id, job.organization_id, reason)
