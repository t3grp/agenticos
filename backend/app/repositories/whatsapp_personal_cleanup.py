"""Owner-scoped account and retryable logout persistence."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, delete, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.agent_exposure import AgentExposure
from app.db.models.channel_bot import ChannelBot
from app.db.models.channel_identity import ChannelIdentity
from app.db.models.organization import Organization, OrganizationMember
from app.db.models.user import User
from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount
from app.db.models.whatsapp_personal_cleanup import WhatsAppPersonalCleanup


async def owner_access(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, for_update: bool = False
) -> tuple[bool, bool]:
    """Return active membership and org opt-in, optionally locked for a write."""
    query = (
        select(Organization, OrganizationMember, User)
        .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
        .join(User, User.id == OrganizationMember.user_id)
        .where(
            Organization.id == organization_id,
            OrganizationMember.user_id == user_id,
            User.is_active.is_(True),
        )
    )
    if for_update:
        # Name the locked tables: the membership's eager `custom_role` join is
        # a LEFT OUTER JOIN, and PostgreSQL refuses a bare FOR UPDATE that
        # reaches its nullable side. The custom role itself stays unlocked.
        query = query.with_for_update(of=(Organization, OrganizationMember, User))
    result = await db.execute(query)
    rows = result.tuples().all()
    if not rows:
        return False, False
    organization, _, _ = rows[0]
    return True, organization.whatsapp_personal_enabled


async def owner_account(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, for_update: bool = False
) -> WhatsAppPersonalAccount | None:
    query = select(WhatsAppPersonalAccount).where(
        WhatsAppPersonalAccount.organization_id == organization_id,
        WhatsAppPersonalAccount.owner_user_id == user_id,
    )
    if for_update:
        query = query.with_for_update().execution_options(populate_existing=True)
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def account_for_update(
    db: AsyncSession, *, organization_id: UUID, account_id: UUID
) -> WhatsAppPersonalAccount | None:
    result = await db.execute(
        select(WhatsAppPersonalAccount)
        .where(
            WhatsAppPersonalAccount.organization_id == organization_id,
            WhatsAppPersonalAccount.id == account_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def account(
    db: AsyncSession, *, organization_id: UUID, account_id: UUID
) -> WhatsAppPersonalAccount | None:
    """Read an account without locking it to learn which owner row to lock first."""
    result = await db.execute(
        select(WhatsAppPersonalAccount).where(
            WhatsAppPersonalAccount.organization_id == organization_id,
            WhatsAppPersonalAccount.id == account_id,
        )
    )
    return result.scalar_one_or_none()


async def bot_for_update(
    db: AsyncSession, *, organization_id: UUID, account_id: UUID
) -> ChannelBot | None:
    result = await db.execute(
        select(ChannelBot)
        .where(
            ChannelBot.id == account_id,
            ChannelBot.organization_id == organization_id,
            ChannelBot.platform == "whatsapp_personal",
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def owner_cleanup(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, for_update: bool = False
) -> WhatsAppPersonalCleanup | None:
    query = (
        select(WhatsAppPersonalCleanup)
        .where(
            WhatsAppPersonalCleanup.organization_id == organization_id,
            WhatsAppPersonalCleanup.owner_user_id == user_id,
        )
        .order_by(WhatsAppPersonalCleanup.created_at.desc(), WhatsAppPersonalCleanup.id.desc())
        .limit(1)
    )
    if for_update:
        query = query.with_for_update().execution_options(populate_existing=True)
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def cleanup_for_generation(
    db: AsyncSession, *, account_id: UUID, generation: UUID, for_update: bool = False
) -> WhatsAppPersonalCleanup | None:
    query = select(WhatsAppPersonalCleanup).where(
        WhatsAppPersonalCleanup.account_id == account_id,
        WhatsAppPersonalCleanup.generation == generation,
    )
    if for_update:
        query = query.with_for_update().execution_options(populate_existing=True)
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def cleanup_by_id(
    db: AsyncSession, *, cleanup_id: UUID, for_update: bool = False
) -> WhatsAppPersonalCleanup | None:
    query = select(WhatsAppPersonalCleanup).where(WhatsAppPersonalCleanup.id == cleanup_id)
    if for_update:
        query = query.with_for_update().execution_options(populate_existing=True)
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def owner_accounts(
    db: AsyncSession, *, organization_id: UUID, user_id: UUID, for_update: bool = False
) -> list[WhatsAppPersonalAccount]:
    query = select(WhatsAppPersonalAccount).where(
        WhatsAppPersonalAccount.organization_id == organization_id,
        WhatsAppPersonalAccount.owner_user_id == user_id,
    )
    if for_update:
        query = query.with_for_update().execution_options(populate_existing=True)
    result = await db.execute(query.order_by(WhatsAppPersonalAccount.id))
    return list(result.scalars().all())


async def organization_accounts(
    db: AsyncSession, *, organization_id: UUID, for_update: bool = False
) -> list[WhatsAppPersonalAccount]:
    query = (
        select(WhatsAppPersonalAccount)
        .join(Organization, Organization.id == WhatsAppPersonalAccount.organization_id)
        .where(
            Organization.id == organization_id,
            Organization.whatsapp_personal_enabled.is_(False),
        )
    )
    if for_update:
        query = query.with_for_update(of=WhatsAppPersonalAccount)
    result = await db.execute(query.order_by(WhatsAppPersonalAccount.id))
    return list(result.scalars().all())


async def accounts_for_sweep(
    db: AsyncSession, *, disabled_orgs_only: bool, limit: int = 100
) -> list[WhatsAppPersonalAccount]:
    orphan = and_(
        WhatsAppPersonalAccount.state == "disconnected",
        ~exists().where(
            WhatsAppPersonalCleanup.account_id == WhatsAppPersonalAccount.id,
            WhatsAppPersonalCleanup.generation
            == func.coalesce(
                WhatsAppPersonalAccount.cleanup_generation,
                WhatsAppPersonalAccount.authorization_generation,
            ),
        ),
    )
    active = WhatsAppPersonalAccount.state != "disconnected"
    if disabled_orgs_only:
        active = and_(active, Organization.whatsapp_personal_enabled.is_(False))
    query = (
        select(WhatsAppPersonalAccount)
        .join(Organization, Organization.id == WhatsAppPersonalAccount.organization_id)
        .where(or_(active, orphan))
        .order_by(WhatsAppPersonalAccount.id)
        .limit(limit)
    )
    query = query.with_for_update(of=WhatsAppPersonalAccount, skip_locked=True)
    result = await db.execute(query)
    return list(result.scalars().all())


async def due_cleanups(
    db: AsyncSession, *, now: datetime, limit: int = 100
) -> list[WhatsAppPersonalCleanup]:
    result = await db.execute(
        select(WhatsAppPersonalCleanup)
        .where(
            WhatsAppPersonalCleanup.status.in_(("pending", "failed")),
            WhatsAppPersonalCleanup.next_attempt_at <= now,
            WhatsAppPersonalCleanup.expires_at > now,
        )
        .order_by(WhatsAppPersonalCleanup.next_attempt_at, WhatsAppPersonalCleanup.created_at)
        .limit(limit)
    )
    return list(result.scalars().all())


async def auth_retention_due(
    db: AsyncSession, *, cutoff: datetime, limit: int = 100
) -> list[WhatsAppPersonalCleanup]:
    """Find retained snapshots whose fixed retry period has ended."""
    result = await db.execute(
        select(WhatsAppPersonalCleanup)
        .where(
            WhatsAppPersonalCleanup.created_at <= cutoff,
            WhatsAppPersonalCleanup.auth_state_encrypted.is_not(None),
            WhatsAppPersonalCleanup.status.in_(("pending", "failed")),
        )
        .order_by(WhatsAppPersonalCleanup.created_at)
        .limit(limit)
    )
    return list(result.scalars().all())


async def expired_cleanups(
    db: AsyncSession, *, now: datetime, limit: int = 100
) -> list[WhatsAppPersonalCleanup]:
    result = await db.execute(
        select(WhatsAppPersonalCleanup)
        .where(
            WhatsAppPersonalCleanup.expires_at <= now,
            WhatsAppPersonalCleanup.status.in_(("pending", "failed", "local_erased")),
        )
        .order_by(WhatsAppPersonalCleanup.expires_at)
        .limit(limit)
    )
    return list(result.scalars().all())


async def delete_owner_records(db: AsyncSession, *, account_id: UUID) -> None:
    """Erase personal channel identity and bot rows scoped to this account only."""
    await db.execute(
        delete(ChannelIdentity).where(
            ChannelIdentity.platform == "whatsapp_personal",
            ChannelIdentity.server_url == str(account_id),
        )
    )
    await db.execute(
        delete(ChannelBot).where(
            ChannelBot.id == account_id,
            ChannelBot.platform == "whatsapp_personal",
        )
    )


async def invalidate_owner_records(db: AsyncSession, *, account_id: UUID) -> None:
    """Stop admission on the account's scoped identity and exposure rows."""
    from uuid import uuid4

    generation = uuid4()
    await db.execute(
        update(ChannelIdentity)
        .where(
            ChannelIdentity.platform == "whatsapp_personal",
            ChannelIdentity.server_url == str(account_id),
        )
        .values(is_active=False, user_id=None, authorization_generation=generation)
    )
    await db.execute(
        update(AgentExposure)
        .where(
            AgentExposure.channel_bot_id == account_id,
            AgentExposure.surface == "whatsapp_personal",
        )
        .values(is_active=False, observation_generation=generation)
    )


async def delete_account(db: AsyncSession, *, organization_id: UUID, account_id: UUID) -> None:
    await db.execute(
        delete(WhatsAppPersonalAccount).where(
            WhatsAppPersonalAccount.id == account_id,
            WhatsAppPersonalAccount.organization_id == organization_id,
        )
    )
