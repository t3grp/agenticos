"""Database admission for personal WhatsApp bridge operations."""

from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.channel_bot import ChannelBot
from app.db.models.organization import Organization, OrganizationMember
from app.db.models.user import User
from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount
from app.repositories import whatsapp_personal_cleanup as cleanup_repo


def _admitted_query() -> Select[WhatsAppPersonalAccount]:
    account = WhatsAppPersonalAccount
    return (
        select(account)
        .join(Organization, Organization.id == account.organization_id)
        .join(
            OrganizationMember,
            (OrganizationMember.organization_id == account.organization_id)
            & (OrganizationMember.user_id == account.owner_user_id),
        )
        .join(User, User.id == account.owner_user_id)
        .where(
            Organization.whatsapp_personal_enabled.is_(True),
            User.is_active.is_(True),
            account.consent_at.is_not(None),
            account.consent_version != "",
            account.state.in_(("pairing", "authenticated")),
        )
    )


async def get_admitted(
    db: AsyncSession, *, account_id: UUID, generation: UUID
) -> WhatsAppPersonalAccount | None:
    # Discover the owner without locking. The owner-access rows must be locked
    # before the account, matching unlink and owner-removal paths.
    candidate = (
        await db.execute(
            select(
                WhatsAppPersonalAccount.organization_id, WhatsAppPersonalAccount.owner_user_id
            ).where(WhatsAppPersonalAccount.id == account_id)
        )
    ).one_or_none()
    if candidate is None:
        return None
    organization_id, owner_user_id = candidate
    active, enabled = await cleanup_repo.owner_access(
        db, organization_id=organization_id, user_id=owner_user_id, for_update=True
    )
    if not active or not enabled:
        return None
    result = await db.execute(
        _admitted_query()
        .where(
            WhatsAppPersonalAccount.id == account_id,
            WhatsAppPersonalAccount.authorization_generation == generation,
            WhatsAppPersonalAccount.organization_id == organization_id,
            WhatsAppPersonalAccount.owner_user_id == owner_user_id,
        )
        .with_for_update(of=WhatsAppPersonalAccount)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def list_admitted(db: AsyncSession) -> list[WhatsAppPersonalAccount]:
    # Stable owner ordering avoids taking different owner/account sequences in
    # concurrent session enumeration. Revalidate each row after locking it.
    candidates = await db.execute(
        _admitted_query()
        .order_by(
            WhatsAppPersonalAccount.organization_id,
            WhatsAppPersonalAccount.owner_user_id,
            WhatsAppPersonalAccount.id,
        )
        .execution_options(populate_existing=True)
    )
    result: list[WhatsAppPersonalAccount] = []
    for candidate in candidates.scalars().all():
        admitted = await get_admitted(
            db, account_id=candidate.id, generation=candidate.authorization_generation
        )
        if admitted is not None:
            result.append(admitted)
    return result


def _recovery_query() -> Select[WhatsAppPersonalAccount]:
    """Fresh MVCC admission without row locks across the bridge request."""
    account = WhatsAppPersonalAccount
    return (
        select(account)
        .join(Organization, Organization.id == account.organization_id)
        .join(
            OrganizationMember,
            (OrganizationMember.organization_id == account.organization_id)
            & (OrganizationMember.user_id == account.owner_user_id),
        )
        .join(User, User.id == account.owner_user_id)
        .join(ChannelBot, ChannelBot.id == account.id)
        .where(
            account.state.in_(("pairing", "authenticated")),
            account.auth_state_encrypted.is_not(None),
            account.consent_at.is_not(None),
            account.consent_version != "",
            Organization.whatsapp_personal_enabled.is_(True),
            User.is_active.is_(True),
            ChannelBot.is_active.is_(True),
            ChannelBot.webhook_mode.is_(True),
            ChannelBot.platform == "whatsapp_personal",
            ChannelBot.organization_id == account.organization_id,
            ChannelBot.authorization_generation == account.authorization_generation,
        )
        .execution_options(populate_existing=True)
    )


async def recovery_candidate(
    db: AsyncSession, *, account_id: UUID, generation: UUID
) -> WhatsAppPersonalAccount | None:
    # Revalidate under the same owner-before-account locks as normal admission.
    if await get_admitted(db, account_id=account_id, generation=generation) is None:
        return None
    result = await db.execute(
        _recovery_query().where(
            WhatsAppPersonalAccount.id == account_id,
            WhatsAppPersonalAccount.authorization_generation == generation,
        )
    )
    return result.scalar_one_or_none()


async def list_recovery_candidates(db: AsyncSession) -> list[WhatsAppPersonalAccount]:
    result = await db.execute(_recovery_query().order_by(WhatsAppPersonalAccount.id))
    return list(result.scalars().all())
