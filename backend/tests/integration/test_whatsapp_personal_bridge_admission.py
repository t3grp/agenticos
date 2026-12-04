"""Postgres-backed bridge admission enforces ownership, opt-in and generation."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.organization import OrganizationMember
from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount
from app.repositories import whatsapp_personal_bridge as bridge_repo
from tests.integration.workflow_run_support import seed_member

pytestmark = [pytest.mark.anyio, pytest.mark.security]


def _account(org_id: UUID, owner_id: UUID) -> WhatsAppPersonalAccount:
    return WhatsAppPersonalAccount(
        id=uuid4(),
        organization_id=org_id,
        owner_user_id=owner_id,
        authorization_generation=uuid4(),
        consent_at=datetime.now(UTC),
        consent_version="synthetic-test-v1",
        secret_key_version=1,
        state="authenticated",
    )


async def test_admission_is_tenant_bound_and_requires_current_generation_and_opt_in(
    db: AsyncSession,
) -> None:
    owner, org = await seed_member(db)
    other_owner, other_org = await seed_member(db)
    org.whatsapp_personal_enabled = True
    other_org.whatsapp_personal_enabled = True
    account = _account(org.id, owner.id)
    other = _account(other_org.id, other_owner.id)
    db.add_all([account, other])
    await db.flush()

    assert (
        await bridge_repo.get_admitted(
            db, account_id=account.id, generation=account.authorization_generation
        )
        is account
    )
    # A token from a different account and a stale generation cannot authorize this account.
    assert (
        await bridge_repo.get_admitted(
            db, account_id=account.id, generation=other.authorization_generation
        )
        is None
    )
    old_generation = account.authorization_generation
    account.authorization_generation = uuid4()
    await db.flush()
    assert (
        await bridge_repo.get_admitted(db, account_id=account.id, generation=old_generation) is None
    )
    assert (
        await bridge_repo.get_admitted(
            db, account_id=uuid4(), generation=account.authorization_generation
        )
        is None
    )

    org.whatsapp_personal_enabled = False
    await db.flush()
    assert (
        await bridge_repo.get_admitted(
            db, account_id=account.id, generation=account.authorization_generation
        )
        is None
    )
    listed = await bridge_repo.list_admitted(db)
    assert account not in listed
    assert other in listed

    org.whatsapp_personal_enabled = True
    owner.is_active = False
    await db.flush()
    assert (
        await bridge_repo.get_admitted(
            db, account_id=account.id, generation=account.authorization_generation
        )
        is None
    )
    assert account not in await bridge_repo.list_admitted(db)


async def test_removed_member_is_never_admitted(db: AsyncSession) -> None:
    owner, org = await seed_member(db)
    org.whatsapp_personal_enabled = True
    account = _account(org.id, owner.id)
    db.add(account)
    await db.flush()
    account_id, generation = account.id, account.authorization_generation
    await db.execute(
        delete(OrganizationMember).where(
            OrganizationMember.organization_id == org.id,
            OrganizationMember.user_id == owner.id,
        )
    )
    await db.flush()
    assert await bridge_repo.get_admitted(db, account_id=account_id, generation=generation) is None
    assert not await bridge_repo.list_admitted(db)


@pytest.mark.parametrize(
    "field,value",
    [
        ("consent_at", None),
        ("consent_version", None),
        ("consent_version", ""),
        ("state", "disconnected"),
        ("state", "error"),
    ],
)
async def test_invalid_consent_or_inactive_state_is_never_admitted(
    db: AsyncSession, field: str, value: str | None
) -> None:
    owner, org = await seed_member(db)
    org.whatsapp_personal_enabled = True
    account = _account(org.id, owner.id)
    db.add(account)
    await db.flush()
    if value is None:
        # Exercise the query defense even against legacy or corrupt nullable rows.
        await db.execute(
            text(f"ALTER TABLE whatsapp_personal_accounts ALTER COLUMN {field} DROP NOT NULL")
        )
    statements = {
        "consent_at": "UPDATE whatsapp_personal_accounts SET consent_at = :value WHERE id = :id",
        "consent_version": "UPDATE whatsapp_personal_accounts SET consent_version = :value WHERE id = :id",
        "state": "UPDATE whatsapp_personal_accounts SET state = :value WHERE id = :id",
    }
    await db.execute(text(statements[field]), {"value": value, "id": account.id})
    assert (
        await bridge_repo.get_admitted(
            db, account_id=account.id, generation=account.authorization_generation
        )
        is None
    )
    assert account not in await bridge_repo.list_admitted(db)
