"""PostgreSQL proves unlink fencing and cleanup persistence across retries."""

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import AuthContext
from app.db.models.background_job import BackgroundJob
from app.db.models.organization import OrganizationMember
from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount
from app.db.models.whatsapp_personal_cleanup import WhatsAppPersonalCleanup
from app.repositories import whatsapp_personal_bridge, whatsapp_personal_provisioning
from app.services.whatsapp_personal_linking import WhatsAppPersonalLinkingService
from tests.integration.workflow_run_support import seed_member

pytestmark = [pytest.mark.anyio, pytest.mark.security]


async def test_repeated_unlink_preserves_original_cleanup_and_revokes_admission(db: AsyncSession):
    owner, org = await seed_member(db)
    org.whatsapp_personal_enabled = True
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.auth_state_encrypted = "synthetic-sealed-state"
    account.state = "authenticated"
    old_generation, account_id = account.authorization_generation, account.id
    await db.flush()
    ctx = AuthContext(user_id=owner.id, organization_id=org.id, role="owner")
    service = WhatsAppPersonalLinkingService(db)
    await service.unlink(ctx)
    await db.flush()
    assert (
        await whatsapp_personal_bridge.get_admitted(
            db, account_id=account_id, generation=old_generation
        )
        is None
    )
    await service.unlink(ctx)
    await db.flush()
    cleanups = list(
        (
            await db.execute(
                select(WhatsAppPersonalCleanup).where(
                    WhatsAppPersonalCleanup.account_id == account_id
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(cleanups) == 1
    assert cleanups[0].generation == old_generation
    assert cleanups[0].auth_state_encrypted == "synthetic-sealed-state"
    jobs = list(
        (
            await db.execute(
                select(BackgroundJob).where(BackgroundJob.kind == "stop-whatsapp-personal")
            )
        )
        .scalars()
        .all()
    )
    assert len(jobs) == 1
    assert jobs[0].payload["generation"] == str(old_generation)
    assert "synthetic-sealed-state" not in str(jobs[0].payload)


@pytest.mark.parametrize("lease", [False, True])
async def test_noauth_generation_queues_revocation_even_if_lease_is_absent(
    db: AsyncSession, lease: bool
):
    owner, org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    if lease:
        account.bridge_start_lease_until = datetime.now(UTC) + timedelta(seconds=30)
    account_id, generation = account.id, account.authorization_generation
    cleanup = await WhatsAppPersonalLinkingService(db)._begin_unlink(account)
    await db.flush()
    assert cleanup is not None
    assert cleanup.generation == generation
    assert cleanup.auth_state_encrypted is None
    assert cleanup.status == "pending"
    assert cleanup.next_attempt_at is not None
    assert account.state == "disconnected"
    assert await db.get(WhatsAppPersonalAccount, account_id) is not None
    jobs = list(
        (
            await db.execute(
                select(BackgroundJob).where(BackgroundJob.kind == "stop-whatsapp-personal")
            )
        )
        .scalars()
        .all()
    )
    assert any(job.payload["generation"] == str(generation) for job in jobs)


async def test_disconnected_account_without_cleanup_keeps_its_original_generation(db: AsyncSession):
    owner, org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    generation = account.authorization_generation
    account.state = "disconnected"
    account.cleanup_generation = generation
    account.authorization_generation = uuid4()
    cleanup = await WhatsAppPersonalLinkingService(db)._begin_unlink(account)
    assert cleanup is not None
    assert cleanup.generation == generation
    assert cleanup.status == "pending"
    assert cleanup.next_attempt_at is not None


async def test_other_tenant_cannot_read_or_unlink_owners_account(db: AsyncSession):
    owner, org = await seed_member(db)
    outsider, other_org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.state = "authenticated"
    generation = account.authorization_generation
    await db.flush()
    ctx = AuthContext(user_id=outsider.id, organization_id=other_org.id, role="owner")
    service = WhatsAppPersonalLinkingService(db)
    assert (await service.status(ctx)).state == "unlinked"
    assert (await service.unlink(ctx)).state == "unlinked"
    assert account.state == "authenticated"
    assert account.authorization_generation == generation
    db.add(OrganizationMember(organization_id=org.id, user_id=outsider.id, role="member"))
    await db.flush()
    same_org_ctx = AuthContext(user_id=outsider.id, organization_id=org.id, role="member")
    assert (await service.status(same_org_ctx)).state == "unlinked"
    assert (await service.unlink(same_org_ctx)).state == "unlinked"
    assert account.state == "authenticated"
    assert account.authorization_generation == generation


async def test_migration_trigger_preserves_cleanup_on_direct_account_delete(db: AsyncSession):
    migration_path = (
        Path(__file__).parents[2] / "alembic/versions/0404_whatsapp_personal_cleanup.py"
    )
    spec = importlib.util.spec_from_file_location("whatsapp_cleanup_migration_test", migration_path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    migration.op = MagicMock()
    migration.op.f.side_effect = lambda value: value
    migration.upgrade()
    statements = [call.args[0] for call in migration.op.execute.call_args_list]
    for statement in statements:
        await db.execute(text(statement))

    owner, org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.auth_state_encrypted = "synthetic-sealed-state"
    account_id, generation = account.id, account.authorization_generation
    await db.flush()
    await db.execute(
        delete(WhatsAppPersonalAccount).where(WhatsAppPersonalAccount.id == account_id)
    )
    cleanup = (
        await db.execute(
            select(WhatsAppPersonalCleanup).where(WhatsAppPersonalCleanup.account_id == account_id)
        )
    ).scalar_one()
    assert cleanup.generation == generation
    assert cleanup.auth_state_encrypted == "synthetic-sealed-state"
    assert cleanup.status == "pending"


@pytest.mark.parametrize("status", ["manual_removal_required", "local_erased"])
async def test_existing_unconfirmed_cleanup_is_requeued(
    db: AsyncSession, status: Literal["manual_removal_required", "local_erased"]
):
    owner, org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    generation = account.authorization_generation
    account.state = "disconnected"
    account.cleanup_generation = generation
    account.auth_state_encrypted = "synthetic-sealed-state"
    cleanup = WhatsAppPersonalCleanup(
        organization_id=org.id,
        owner_user_id=owner.id,
        account_id=account.id,
        generation=generation,
        secret_key_version=1,
        status=status,
        expires_at=datetime.now(UTC) - timedelta(days=1),
    )
    db.add(cleanup)
    await db.flush()
    result = await WhatsAppPersonalLinkingService(db)._begin_unlink(account)
    assert result is cleanup
    assert cleanup.status == "pending"
    assert cleanup.auth_state_encrypted == "synthetic-sealed-state"
    assert cleanup.next_attempt_at is not None
    assert cleanup.expires_at > datetime.now(UTC)
