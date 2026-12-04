"""PostgreSQL enforces personal WhatsApp account ownership and tenant boundaries."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.organization import OrganizationMember
from app.db.models.user import User
from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount
from tests.integration.workflow_run_support import seed_member

pytestmark = [pytest.mark.anyio, pytest.mark.security]


def _account(organization_id: UUID, owner_user_id: UUID) -> WhatsAppPersonalAccount:
    return WhatsAppPersonalAccount(
        organization_id=organization_id,
        owner_user_id=owner_user_id,
        consent_at=datetime.now(UTC),
        consent_version="synthetic-test-v1",
        secret_key_version=1,
    )


async def test_database_rejects_nonmember_cross_tenant_and_duplicate_accounts(
    db: AsyncSession,
) -> None:
    """The schema must protect account ownership even when a query forgets a filter."""
    owner, organization = await seed_member(db)
    other_owner, other_organization = await seed_member(db)
    second_owner = User(
        id=uuid4(),
        email=f"{uuid4().hex}@example.com",
        hashed_password="x",
        is_active=True,
    )
    db.add(second_owner)
    await db.flush()
    db.add(
        OrganizationMember(
            id=uuid4(),
            organization_id=organization.id,
            user_id=second_owner.id,
            role="member",
        )
    )
    await db.flush()
    db.add(_account(organization.id, owner.id))
    db.add(_account(organization.id, second_owner.id))
    await db.flush()

    async with db.begin_nested():
        db.add(_account(organization.id, owner.id))
        with pytest.raises(IntegrityError):
            await db.flush()

    async with db.begin_nested():
        db.add(_account(organization.id, other_owner.id))
        with pytest.raises(IntegrityError):
            await db.flush()

    async with db.begin_nested():
        db.add(_account(other_organization.id, second_owner.id))
        with pytest.raises(IntegrityError):
            await db.flush()
