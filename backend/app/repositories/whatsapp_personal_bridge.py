"""Database admission for personal WhatsApp bridge operations."""

from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.organization import Organization, OrganizationMember
from app.db.models.user import User
from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount


def _admitted_query() -> Select[tuple[WhatsAppPersonalAccount]]:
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
        # Serialize admission against concurrent revocation, owner removal and unlink.
        .with_for_update()
    )


async def get_admitted(
    db: AsyncSession, *, account_id: UUID, generation: UUID
) -> WhatsAppPersonalAccount | None:
    result = await db.execute(
        _admitted_query().where(
            WhatsAppPersonalAccount.id == account_id,
            WhatsAppPersonalAccount.authorization_generation == generation,
        )
    )
    return result.scalar_one_or_none()


async def list_admitted(db: AsyncSession) -> list[WhatsAppPersonalAccount]:
    result = await db.execute(_admitted_query().order_by(WhatsAppPersonalAccount.id))
    return list(result.scalars().all())
