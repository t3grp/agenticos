"""Transactional provisioning of owner-bound personal channel records."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.channel_bot import ChannelBot
from app.db.models.organization import Organization, OrganizationMember
from app.db.models.user import User
from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount


async def eligible_owner(db: AsyncSession, *, organization_id: UUID, user_id: UUID) -> bool:
    """Lock live opt-in and membership through the provisioning transaction."""
    result = await db.execute(
        select(Organization.id)
        .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
        .join(User, User.id == OrganizationMember.user_id)
        .where(
            Organization.id == organization_id,
            Organization.whatsapp_personal_enabled.is_(True),
            OrganizationMember.user_id == user_id,
            User.is_active.is_(True),
        )
        .with_for_update()
    )
    return result.scalar_one_or_none() is not None


async def existing(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID
) -> WhatsAppPersonalAccount | None:
    result = await db.execute(
        select(WhatsAppPersonalAccount).where(
            WhatsAppPersonalAccount.organization_id == organization_id,
            WhatsAppPersonalAccount.owner_user_id == user_id,
        )
    )
    return result.scalar_one_or_none()


async def create_pair(
    db: AsyncSession,
    *,
    organization_id: UUID,
    user_id: UUID,
    consent_version: str,
    token_encrypted: str,
    secret_key_version: int,
    account_id: UUID | None = None,
    generation: UUID | None = None,
) -> WhatsAppPersonalAccount:
    account_id = account_id or uuid4()
    generation = generation or uuid4()
    account = WhatsAppPersonalAccount(
        id=account_id,
        organization_id=organization_id,
        owner_user_id=user_id,
        authorization_generation=generation,
        consent_at=datetime.now(UTC),
        consent_version=consent_version,
        secret_key_version=secret_key_version,
        state="pairing",
        pairing_qr_guard_ready=True,
    )
    bot = ChannelBot(
        id=account_id,
        organization_id=organization_id,
        authorization_generation=generation,
        platform="whatsapp_personal",
        name="Personal WhatsApp",
        token_encrypted=token_encrypted,
        secret_key_version=secret_key_version,
        webhook_mode=True,
        is_active=True,
        access_policy={
            "mode": "open",
            "whitelist": [],
            "allowed_groups": [],
            "require_link": True,
            "respond_to_broadcasts": False,
            "rate_limit_rpm": 10,
            "denied_message": "You are not authorised to use this bot.",
        },
        stream_answers=False,
        rate_answers=False,
        transcribe_voice_notes=False,
    )
    db.add_all([account, bot])
    await db.flush()
    return account
