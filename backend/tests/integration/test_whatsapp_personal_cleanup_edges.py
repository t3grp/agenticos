"""Tenant isolation, cleanup races, and the account-delete trigger use Postgres."""

import asyncio
import importlib.util
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError
from app.core.permissions import AuthContext
from app.db.models.channel_bot import ChannelBot
from app.db.models.channel_identity import ChannelIdentity
from app.db.models.organization import OrganizationMember
from app.db.models.whatsapp_personal_cleanup import WhatsAppPersonalCleanup
from app.repositories import whatsapp_personal_cleanup as cleanup_repo
from app.repositories import whatsapp_personal_provisioning
from app.services.whatsapp_personal_linking import (
    WhatsAppPersonalCleanupService,
    WhatsAppPersonalLinkingService,
)
from app.worker.jobs import StopWhatsAppPersonal
from tests.integration.workflow_run_support import seed_member

pytestmark = [pytest.mark.anyio, pytest.mark.security]


async def register_synthetic_owner(db: AsyncSession) -> None:
    from sqlalchemy.dialects.postgresql import insert

    from app.db.models.whatsapp_bridge_owner import WhatsAppBridgeOwner
    from app.repositories import whatsapp_bridge_owner

    await db.execute(insert(WhatsAppBridgeOwner).values(id=1, epoch=0).on_conflict_do_nothing())
    owner_fence = await whatsapp_bridge_owner.lock(db)
    owner_fence.boot_id = uuid4()
    owner_fence.epoch = 1
    await db.flush()


@pytest.mark.parametrize("advance_epoch", [False, True])
async def test_uncertain_stop_reuses_intent_until_fresh_closure_proof(
    db, monkeypatch, advance_epoch
):
    import app.services.whatsapp_personal_linking as linking
    from app.db.models.whatsapp_cleanup_operation import WhatsAppCleanupOperation

    owner, org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.state = "authenticated"
    account.auth_state_encrypted = "synthetic-recovery-snapshot"
    cleanup = await WhatsAppPersonalLinkingService(db)._begin_unlink(account)
    assert cleanup is not None
    await register_synthetic_owner(db)

    @asynccontextmanager
    async def worker_db():
        yield db

    attempts = []

    async def stop(_self, _account, _generation, _auth, operation_id, epoch):
        assert _auth is None
        attempts.append((operation_id, epoch))
        return False

    async def proof(_self, _account, _generation, _operation_id, _epoch):
        return len(attempts) > 1

    monkeypatch.setattr(linking, "_worker_db_context", worker_db)
    monkeypatch.setattr(
        linking, "unseal", lambda *_args, **_kwargs: pytest.fail("stop decrypted recovery state")
    )
    monkeypatch.setattr(linking.WhatsAppPersonalBridgeClient, "stop", stop)
    monkeypatch.setattr(linking.WhatsAppPersonalBridgeClient, "local_revocation_closed", proof)
    job = StopWhatsAppPersonal(
        cleanup_id=cleanup.id,
        account_id=cleanup.account_id,
        organization_id=cleanup.organization_id,
        generation=cleanup.generation,
    )
    await WhatsAppPersonalCleanupService().stop(job)
    if advance_epoch:
        (await linking.owner_repo.lock(db)).epoch += 1
    cleanup.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
    await WhatsAppPersonalCleanupService().stop(job)
    assert len(attempts) == 2 and attempts[0][0] == attempts[1][0]
    assert attempts[1][1] == attempts[0][1] + int(advance_epoch)
    rows = (await db.execute(select(WhatsAppCleanupOperation))).scalars().all()
    assert len(rows) == 1 and rows[0].state == "settled"
    assert cleanup.auth_state_encrypted == "synthetic-recovery-snapshot"


async def test_crashed_stop_intent_is_retried_without_revealing_snapshot(db, monkeypatch):
    import app.services.whatsapp_personal_linking as linking
    from app.db.models.whatsapp_cleanup_operation import WhatsAppCleanupOperation

    owner, org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.auth_state_encrypted = "synthetic-recovery-snapshot"
    cleanup = await WhatsAppPersonalLinkingService(db)._begin_unlink(account)
    assert cleanup is not None
    await register_synthetic_owner(db)
    operation = await linking.operation_repo.create(
        db,
        cleanup_id=cleanup.id,
        account_id=cleanup.account_id,
        generation=cleanup.generation,
        owner_epoch=1,
        kind="stop",
    )
    operation_id = operation.id

    @asynccontextmanager
    async def worker_db():
        yield db

    async def stop(_self, _account, _generation, auth, received_id, _epoch):
        assert auth is None and received_id == operation_id
        return False

    async def proof(_self, _account, _generation, received_id, _epoch):
        assert received_id == operation_id
        return True

    monkeypatch.setattr(linking, "_worker_db_context", worker_db)
    monkeypatch.setattr(linking.WhatsAppPersonalBridgeClient, "stop", stop)
    monkeypatch.setattr(linking.WhatsAppPersonalBridgeClient, "local_revocation_closed", proof)
    await WhatsAppPersonalCleanupService().stop(
        StopWhatsAppPersonal(
            cleanup_id=cleanup.id,
            account_id=cleanup.account_id,
            organization_id=cleanup.organization_id,
            generation=cleanup.generation,
        )
    )
    rows = (await db.execute(select(WhatsAppCleanupOperation))).scalars().all()
    assert len(rows) == 1 and rows[0].id == operation_id and rows[0].state == "settled"
    assert cleanup.auth_state_encrypted == "synthetic-recovery-snapshot"


async def test_multiple_old_stop_intents_each_need_fresh_proof(db, monkeypatch):
    import app.services.whatsapp_personal_linking as linking
    from app.db.models.whatsapp_cleanup_operation import WhatsAppCleanupOperation

    owner, org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.auth_state_encrypted = "synthetic-recovery-snapshot"
    cleanup = await WhatsAppPersonalLinkingService(db)._begin_unlink(account)
    assert cleanup is not None
    await register_synthetic_owner(db)
    for _ in range(2):
        await linking.operation_repo.create(
            db,
            cleanup_id=cleanup.id,
            account_id=cleanup.account_id,
            generation=cleanup.generation,
            owner_epoch=1,
            kind="stop",
        )

    @asynccontextmanager
    async def worker_db():
        yield db

    proof_ids = []

    async def stop(_self, _account, _generation, auth, _operation_id, _epoch):
        assert auth is None
        return False

    async def proof(_self, _account, _generation, operation_id, _epoch):
        proof_ids.append(operation_id)
        return True

    monkeypatch.setattr(linking, "_worker_db_context", worker_db)
    monkeypatch.setattr(linking.WhatsAppPersonalBridgeClient, "stop", stop)
    monkeypatch.setattr(linking.WhatsAppPersonalBridgeClient, "local_revocation_closed", proof)
    job = StopWhatsAppPersonal(
        cleanup_id=cleanup.id,
        account_id=cleanup.account_id,
        organization_id=cleanup.organization_id,
        generation=cleanup.generation,
    )
    await WhatsAppPersonalCleanupService().stop(job)
    assert await linking.operation_repo.has_unsettled_stop(
        db, account_id=cleanup.account_id, generation=cleanup.generation
    )
    cleanup.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
    await WhatsAppPersonalCleanupService().stop(job)
    rows = (await db.execute(select(WhatsAppCleanupOperation))).scalars().all()
    assert len(set(proof_ids)) == len(rows) == 2
    assert all(row.state == "settled" for row in rows)
    assert cleanup.auth_state_encrypted == "synthetic-recovery-snapshot"


async def test_paused_old_stop_cannot_undo_newer_closure_proof(db, engine, monkeypatch):
    import app.services.whatsapp_personal_linking as linking
    from app.db.models.whatsapp_cleanup_operation import WhatsAppCleanupOperation

    owner, org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.auth_state_encrypted = "synthetic-recovery-snapshot"
    cleanup = await WhatsAppPersonalLinkingService(db)._begin_unlink(account)
    assert cleanup is not None
    await register_synthetic_owner(db)
    job = StopWhatsAppPersonal(
        cleanup_id=cleanup.id,
        account_id=cleanup.account_id,
        organization_id=cleanup.organization_id,
        generation=cleanup.generation,
    )
    await db.commit()
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def worker_db():
        async with factory() as session, session.begin():
            yield session

    entered, release = asyncio.Event(), asyncio.Event()
    attempts = []

    async def stop(_self, _account, _generation, auth, operation_id, epoch):
        assert auth is None
        attempts.append((operation_id, epoch))
        if len(attempts) == 1:
            entered.set()
            await release.wait()
        return False

    async def proof(_self, _account, _generation, _operation_id, _epoch):
        return len(attempts) > 1

    monkeypatch.setattr(linking, "_worker_db_context", worker_db)
    monkeypatch.setattr(linking.WhatsAppPersonalBridgeClient, "stop", stop)
    monkeypatch.setattr(linking.WhatsAppPersonalBridgeClient, "local_revocation_closed", proof)
    old = asyncio.create_task(WhatsAppPersonalCleanupService().stop(job))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        async with factory() as session, session.begin():
            current = await cleanup_repo.cleanup_by_id(
                session, cleanup_id=job.cleanup_id, for_update=True
            )
            current.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        await asyncio.wait_for(WhatsAppPersonalCleanupService().stop(job), 5)
        release.set()
        await asyncio.wait_for(old, 5)
        async with factory() as session:
            rows = (await session.execute(select(WhatsAppCleanupOperation))).scalars().all()
            assert len(rows) == 1 and rows[0].state == "settled"
            current = await cleanup_repo.cleanup_by_id(session, cleanup_id=job.cleanup_id)
            assert current.auth_state_encrypted == "synthetic-recovery-snapshot"
        assert len(attempts) == 2 and attempts[0] == attempts[1]
    finally:
        release.set()
        if not old.done():
            await asyncio.wait_for(old, 5)


async def test_corrupt_vault_state_stays_encrypted_when_bridge_unavailable(db, monkeypatch):
    import app.services.whatsapp_personal_linking as linking

    owner, org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.state = "authenticated"
    account.auth_state_encrypted = "malformed"
    service = WhatsAppPersonalLinkingService(db)
    ctx = AuthContext(user_id=owner.id, organization_id=org.id, role="owner")
    cleanup = await service._begin_unlink(account)
    assert cleanup is not None

    @asynccontextmanager
    async def worker_db():
        yield db

    monkeypatch.setattr(linking, "_worker_db_context", worker_db)
    await register_synthetic_owner(db)
    await WhatsAppPersonalCleanupService().stop(
        StopWhatsAppPersonal(
            cleanup_id=cleanup.id,
            account_id=cleanup.account_id,
            organization_id=cleanup.organization_id,
            generation=cleanup.generation,
        )
    )
    # d3154d62ac: an uncertain closure stays pending, not manually
    # resolvable, until a closure proof arrives.
    assert cleanup.status == "pending"
    assert cleanup.last_error_code == "bridge_unavailable"
    assert cleanup.next_attempt_at is not None
    assert cleanup.auth_state_encrypted == "malformed"
    assert not (await service.status(ctx)).manual_removal_required


async def test_expired_unconfirmed_logout_remains_visible(db: AsyncSession):
    owner, org = await seed_member(db)
    cleanup = WhatsAppPersonalCleanup(
        organization_id=org.id,
        owner_user_id=owner.id,
        account_id=uuid4(),
        generation=uuid4(),
        secret_key_version=1,
        status="manual_removal_required",
        expires_at=datetime.now(UTC) - timedelta(days=1),
    )
    db.add(cleanup)
    await db.flush()
    assert cleanup not in await cleanup_repo.expired_cleanups(db, now=datetime.now(UTC))
    ctx = AuthContext(user_id=owner.id, organization_id=org.id, role="owner")
    status = await WhatsAppPersonalLinkingService(db).status(ctx)
    assert status.state == "manual_removal_required"
    assert status.manual_removal_required is True


async def test_owner_account_lookup_is_scoped_by_tenant_and_owner(db: AsyncSession):
    owner, org = await seed_member(db)
    other_owner, other_org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )

    assert await cleanup_repo.owner_account(db, organization_id=org.id, user_id=owner.id) is account
    assert (
        await cleanup_repo.owner_account(db, organization_id=org.id, user_id=other_owner.id) is None
    )
    assert (
        await cleanup_repo.owner_account(db, organization_id=other_org.id, user_id=owner.id) is None
    )


def _migration():
    path = Path(__file__).parents[2] / "alembic/versions/0404_whatsapp_personal_cleanup.py"
    spec = importlib.util.spec_from_file_location("whatsapp_personal_cleanup_migration", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


async def test_upgrade_and_membership_cascade_retry_unknown_generations(
    db: AsyncSession,
):
    migration = _migration()

    def install(session: Session) -> None:
        connection = session.connection()
        connection.execute(
            text(
                "DROP TRIGGER IF EXISTS whatsapp_personal_cleanup_before_delete ON whatsapp_personal_accounts"
            )
        )
        connection.execute(
            text("DROP FUNCTION IF EXISTS preserve_whatsapp_personal_cleanup_before_delete()")
        )
        connection.execute(text("DROP TABLE IF EXISTS whatsapp_personal_cleanups CASCADE"))
        connection.execute(
            text(
                "ALTER TABLE whatsapp_personal_accounts DROP COLUMN IF EXISTS bridge_start_lease_until"
            )
        )
        connection.execute(
            text("ALTER TABLE whatsapp_personal_accounts DROP COLUMN IF EXISTS cleanup_generation")
        )
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            path = Path(__file__).parents[2] / "alembic/versions/0405_whatsapp_verified_erasure.py"
            spec = importlib.util.spec_from_file_location("whatsapp_verified_erasure", path)
            assert spec is not None and spec.loader is not None
            verified_migration = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(verified_migration)
            verified_migration.upgrade()

    legacy_owner, legacy_org = await seed_member(db)
    legacy = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=legacy_org.id,
        user_id=legacy_owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    legacy_id, legacy_generation = legacy.id, legacy.authorization_generation
    await db.flush()
    await db.run_sync(install)
    await db.refresh(legacy)
    assert legacy.bridge_start_lease_until is None
    legacy_cleanup = await WhatsAppPersonalLinkingService(db)._begin_unlink(legacy)
    assert legacy_cleanup is not None
    assert legacy_cleanup.account_id == legacy_id
    assert legacy_cleanup.generation == legacy_generation
    assert legacy_cleanup.status == "pending"
    assert legacy_cleanup.auth_state_encrypted is None
    assert legacy_cleanup.next_attempt_at is not None

    owner, org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.state = "disconnected"
    db.add(
        ChannelIdentity(
            platform="whatsapp_personal",
            server_url=str(account.id),
            platform_user_id="synthetic-device",
            user_id=owner.id,
        )
    )
    member = await db.scalar(
        select(OrganizationMember).where(
            OrganizationMember.organization_id == org.id,
            OrganizationMember.user_id == owner.id,
        )
    )
    await db.flush()
    assert member is not None
    await db.delete(member)
    await db.flush()

    cleanup = await db.scalar(
        select(WhatsAppPersonalCleanup).where(WhatsAppPersonalCleanup.account_id == account.id)
    )
    assert cleanup is not None
    assert cleanup.status == "pending"
    assert cleanup.auth_state_encrypted is None
    assert cleanup.next_attempt_at is not None
    assert await db.scalar(select(ChannelBot.id).where(ChannelBot.id == account.id)) is None
    assert (
        await db.scalar(
            select(ChannelIdentity.id).where(
                ChannelIdentity.platform == "whatsapp_personal",
                ChannelIdentity.server_url == str(account.id),
            )
        )
        is None
    )

    never_owner, never_org = await seed_member(db)
    never = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=never_org.id,
        user_id=never_owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    db.add(
        ChannelIdentity(
            platform="whatsapp_personal",
            server_url=str(never.id),
            platform_user_id="synthetic-never-paired",
            user_id=never_owner.id,
        )
    )
    never_member = await db.scalar(
        select(OrganizationMember).where(
            OrganizationMember.organization_id == never_org.id,
            OrganizationMember.user_id == never_owner.id,
        )
    )
    await db.flush()
    never_generation = never.authorization_generation
    assert never_member is not None
    await db.delete(never_member)
    await db.flush()
    never_cleanup = await db.scalar(
        select(WhatsAppPersonalCleanup).where(WhatsAppPersonalCleanup.account_id == never.id)
    )
    assert never_cleanup is not None
    assert never_cleanup.generation == never_generation
    assert never_cleanup.status == "pending"
    assert never_cleanup.auth_state_encrypted is None
    assert never_cleanup.next_attempt_at is not None
    assert await db.scalar(select(ChannelBot.id).where(ChannelBot.id == never.id)) is None
    assert (
        await db.scalar(
            select(ChannelIdentity.id).where(
                ChannelIdentity.platform == "whatsapp_personal",
                ChannelIdentity.server_url == str(never.id),
            )
        )
        is None
    )

    conflict_owner, conflict_org = await seed_member(db)
    conflict = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=conflict_org.id,
        user_id=conflict_owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=2,
    )
    conflict.auth_state_encrypted = "synthetic-sealed-state"
    prior = WhatsAppPersonalCleanup(
        organization_id=conflict_org.id,
        owner_user_id=conflict_owner.id,
        account_id=conflict.id,
        generation=conflict.authorization_generation,
        secret_key_version=1,
        status="manual_removal_required",
        expires_at=datetime.now(UTC) - timedelta(days=1),
    )
    db.add(prior)
    conflict_member = await db.scalar(
        select(OrganizationMember).where(
            OrganizationMember.organization_id == conflict_org.id,
            OrganizationMember.user_id == conflict_owner.id,
        )
    )
    await db.flush()
    assert conflict_member is not None
    await db.delete(conflict_member)
    await db.flush()
    await db.refresh(prior)
    assert prior.status == "pending"
    assert prior.auth_state_encrypted == "synthetic-sealed-state"
    assert prior.secret_key_version == 2
    assert prior.next_attempt_at is not None

    erased_owner, erased_org = await seed_member(db)
    erased = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=erased_org.id,
        user_id=erased_owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    erased.state = "disconnected"
    erased_generation = erased.authorization_generation
    erased.authorization_generation = uuid4()
    db.add(
        WhatsAppPersonalCleanup(
            organization_id=erased_org.id,
            owner_user_id=erased_owner.id,
            account_id=erased.id,
            generation=erased_generation,
            auth_state_encrypted=None,
            secret_key_version=1,
            status="local_erased",
            expires_at=datetime.now(UTC) + timedelta(days=90),
        )
    )
    erased_member = await db.scalar(
        select(OrganizationMember).where(
            OrganizationMember.organization_id == erased_org.id,
            OrganizationMember.user_id == erased_owner.id,
        )
    )
    await db.flush()
    assert erased_member is not None
    await db.delete(erased_member)
    await db.flush()
    assert (
        len(
            list(
                (
                    await db.execute(
                        select(WhatsAppPersonalCleanup).where(
                            WhatsAppPersonalCleanup.account_id == erased.id
                        )
                    )
                )
                .scalars()
                .all()
            )
        )
        == 2
    )
    await db.rollback()


async def test_local_erasure_waits_for_stop_and_survives_its_failed_result(
    db: AsyncSession, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
):
    import app.services.whatsapp_personal_linking as linking_module

    owner, org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.state = "authenticated"
    account.linked_at = datetime.now(UTC)
    account.auth_state_encrypted = "synthetic-sealed-state"
    ctx = AuthContext(user_id=owner.id, organization_id=org.id, role="owner")
    await WhatsAppPersonalLinkingService(db).unlink(ctx)
    cleanup = await cleanup_repo.owner_cleanup(db, organization_id=org.id, user_id=owner.id)
    assert cleanup is not None
    job = StopWhatsAppPersonal(
        cleanup_id=cleanup.id,
        account_id=cleanup.account_id,
        organization_id=cleanup.organization_id,
        generation=cleanup.generation,
    )
    await register_synthetic_owner(db)
    await db.commit()

    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def worker_db_context():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    entered, release = asyncio.Event(), asyncio.Event()

    async def hold_stop(*_args, **_kwargs) -> bool:
        entered.set()
        await release.wait()
        return False

    monkeypatch.setattr(linking_module, "_worker_db_context", worker_db_context)
    monkeypatch.setattr(linking_module, "unseal", lambda *_args, **_kwargs: "{}")
    monkeypatch.setattr(linking_module.WhatsAppPersonalBridgeClient, "stop", hold_stop)
    stop_task = asyncio.create_task(WhatsAppPersonalCleanupService().stop(job))
    await asyncio.wait_for(entered.wait(), timeout=5)

    async with factory() as erase_db:
        erase_task = asyncio.create_task(
            WhatsAppPersonalLinkingService(erase_db).erase_locally(ctx, confirmed=True)
        )
        try:
            with pytest.raises(ConflictError, match="awaiting local socket closure"):
                await asyncio.wait_for(erase_task, timeout=5)
        finally:
            release.set()
            await asyncio.wait_for(stop_task, timeout=5)
        await erase_db.commit()
        stored = await cleanup_repo.cleanup_by_id(erase_db, cleanup_id=cleanup.id)
        assert stored is not None
        # d3154d62ac: the unconfirmed stop leaves no closure proof, so the
        # cleanup stays pending rather than failed.
        assert stored.status == "pending"
        assert stored.auth_state_encrypted == "synthetic-sealed-state"


async def test_disconnected_rows_do_not_starve_sweep_selection(db: AsyncSession):
    from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount

    disconnected_owner, disconnected_org = await seed_member(db)
    active_owner, active_org = await seed_member(db)
    disconnected = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=disconnected_org.id,
        user_id=disconnected_owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    disconnected.state = "disconnected"
    disconnected.auth_state_encrypted = "synthetic-sealed-state"
    active = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=active_org.id,
        user_id=active_owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    await db.flush()
    # An orphan is actionable once. Once captured, it cannot occupy the limit.
    rows = await cleanup_repo.accounts_for_sweep(db, disabled_orgs_only=False, limit=10)
    assert {row.id for row in rows} == {active.id, disconnected.id}
    ctx = AuthContext(
        user_id=disconnected_owner.id, organization_id=disconnected_org.id, role="owner"
    )
    service = WhatsAppPersonalLinkingService(db)
    assert (await service.status(ctx)).state == "failed"
    cleanup = await service._begin_unlink(disconnected)
    assert cleanup is not None and cleanup.auth_state_encrypted == "synthetic-sealed-state"
    await db.flush()
    rows = await cleanup_repo.accounts_for_sweep(db, disabled_orgs_only=False, limit=1)
    assert [row.id for row in rows] == [active.id]
    assert (
        await db.scalar(
            select(WhatsAppPersonalAccount.id).where(WhatsAppPersonalAccount.id == disconnected.id)
        )
        == disconnected.id
    )


async def test_old_erased_tombstone_does_not_hide_new_disconnected_generation(db):
    owner, org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.state = "disconnected"
    account.auth_state_encrypted = "new-synthetic-ciphertext"
    new_generation = account.authorization_generation
    old = WhatsAppPersonalCleanup(
        organization_id=org.id,
        owner_user_id=owner.id,
        account_id=account.id,
        generation=uuid4(),
        secret_key_version=1,
        status="local_erased",
        expires_at=datetime.now(UTC) + timedelta(days=90),
    )
    db.add(old)
    await db.flush()
    assert account in await cleanup_repo.accounts_for_sweep(db, disabled_orgs_only=False)
    service = WhatsAppPersonalLinkingService(db)
    ctx = AuthContext(user_id=owner.id, organization_id=org.id, role="owner")
    assert (await service.status(ctx)).state == "failed"
    cleanup = await service._begin_unlink(account)
    assert cleanup is not None and cleanup.generation == new_generation
    assert cleanup.auth_state_encrypted == "new-synthetic-ciphertext"
    assert cleanup.status == "pending"
    assert account.cleanup_generation == new_generation
    assert account not in await cleanup_repo.accounts_for_sweep(db, disabled_orgs_only=False)
    assert old.status == "local_erased"


async def test_delayed_old_cleanup_preserves_new_disconnected_generation(db):
    owner, org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.state = "disconnected"
    account.auth_state_encrypted = "new-synthetic-ciphertext"
    old = WhatsAppPersonalCleanup(
        organization_id=org.id,
        owner_user_id=owner.id,
        account_id=account.id,
        generation=uuid4(),
        secret_key_version=1,
        status="pending",
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    db.add(old)
    await db.flush()
    await WhatsAppPersonalCleanupService()._drop_account_rows(db, old, account)
    await db.flush()
    persisted = await cleanup_repo.owner_account(db, organization_id=org.id, user_id=owner.id)
    assert persisted is not None
    assert persisted.auth_state_encrypted == "new-synthetic-ciphertext"
    assert persisted.authorization_generation != old.generation


async def test_missing_vault_key_does_not_expose_snapshot_during_stop(db, monkeypatch):
    import app.services.whatsapp_personal_linking as linking
    from app.core.exceptions import ConfigurationError

    owner, org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.state = "authenticated"
    account.auth_state_encrypted = "synthetic-ciphertext"
    service = WhatsAppPersonalLinkingService(db)
    cleanup = await service._begin_unlink(account)
    assert cleanup is not None

    @asynccontextmanager
    async def worker_db():
        yield db

    monkeypatch.setattr(linking, "_worker_db_context", worker_db)
    await register_synthetic_owner(db)

    def missing_key(*args, **kwargs):
        raise ConfigurationError(message="Vault key unavailable")

    monkeypatch.setattr(linking, "unseal", missing_key)
    await WhatsAppPersonalCleanupService().stop(
        StopWhatsAppPersonal(
            cleanup_id=cleanup.id,
            account_id=cleanup.account_id,
            organization_id=cleanup.organization_id,
            generation=cleanup.generation,
        )
    )
    # d3154d62ac: an uncertain closure stays pending, not manually
    # resolvable, until a closure proof arrives.
    assert cleanup.status == "pending"
    assert cleanup.auth_state_encrypted == "synthetic-ciphertext"
    assert cleanup.next_attempt_at is not None
    assert cleanup.last_error_code == "bridge_unavailable"
    status = await service.status(
        AuthContext(user_id=owner.id, organization_id=org.id, role="owner")
    )
    assert not status.manual_removal_required


async def test_expired_cleanup_keeps_snapshot_and_retries_without_closure_proof(db, monkeypatch):
    import app.services.whatsapp_personal_linking as linking

    owner, org = await seed_member(db)
    cleanup = WhatsAppPersonalCleanup(
        organization_id=org.id,
        owner_user_id=owner.id,
        account_id=uuid4(),
        generation=uuid4(),
        secret_key_version=1,
        status="failed",
        auth_state_encrypted="synthetic-envelope",
        next_attempt_at=datetime.now(UTC) - timedelta(seconds=1),
        expires_at=datetime.now(UTC) - timedelta(days=1),
    )
    db.add(cleanup)
    await db.flush()

    @asynccontextmanager
    async def worker_db():
        yield db

    monkeypatch.setattr(linking, "_worker_db_context", worker_db)
    await register_synthetic_owner(db)
    monkeypatch.setattr(linking, "unseal", lambda *args, **kwargs: "{}")

    async def pending(*args, **kwargs):
        return False

    monkeypatch.setattr(linking.WhatsAppPersonalBridgeClient, "stop", pending)
    await WhatsAppPersonalCleanupService().stop(
        StopWhatsAppPersonal(
            cleanup_id=cleanup.id,
            account_id=cleanup.account_id,
            organization_id=cleanup.organization_id,
            generation=cleanup.generation,
        )
    )
    assert cleanup.auth_state_encrypted == "synthetic-envelope"
    # d3154d62ac: without a closure proof the cleanup stays pending and
    # retries; it is not failed or manually resolvable.
    assert cleanup.status == "pending"
    assert cleanup.expires_at > datetime.now(UTC)
    assert cleanup.next_attempt_at > datetime.now(UTC)


async def test_sweep_retains_expired_unconfirmed_cleanup(db, monkeypatch):
    import app.services.whatsapp_personal_linking as linking

    owner, org = await seed_member(db)
    cleanup = WhatsAppPersonalCleanup(
        organization_id=org.id,
        owner_user_id=owner.id,
        account_id=uuid4(),
        generation=uuid4(),
        secret_key_version=1,
        status="failed",
        auth_state_encrypted="synthetic-envelope",
        next_attempt_at=None,
        expires_at=datetime.now(UTC) - timedelta(days=1),
    )
    db.add(cleanup)
    await db.flush()

    @asynccontextmanager
    async def worker_db():
        yield db

    queued = []

    async def queue(_self, item):
        queued.append(item.id)

    monkeypatch.setattr(linking, "_worker_db_context", worker_db)
    monkeypatch.setattr(linking.WhatsAppPersonalLinkingService, "_queue_stop", queue)
    monkeypatch.setattr(linking.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    await WhatsAppPersonalCleanupService().sweep()
    assert cleanup.auth_state_encrypted == "synthetic-envelope"
    assert cleanup.status == "failed"
    assert cleanup.expires_at > datetime.now(UTC)
    assert cleanup.next_attempt_at is not None
    assert cleanup.id in queued


@pytest.mark.parametrize("local_proof", [False, True])
async def test_manual_erasure_requires_bound_local_closure_even_with_corrupt_expired_auth(
    db: AsyncSession, monkeypatch, local_proof: bool
):
    import app.services.whatsapp_personal_linking as linking

    @asynccontextmanager
    async def worker_db():
        # This test checks erasure binding; separate-transaction lease behavior
        # is exercised by the concurrent worker fixture.
        yield db

    monkeypatch.setattr(linking, "_worker_db_context", worker_db)
    await register_synthetic_owner(db)

    owner, org = await seed_member(db)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.state = "authenticated"
    account.auth_state_encrypted = "corrupt-synthetic-ciphertext"
    ctx = AuthContext(user_id=owner.id, organization_id=org.id, role="owner")
    service = WhatsAppPersonalLinkingService(db)
    cleanup = await service._begin_unlink(account)
    assert cleanup is not None
    cleanup.expires_at = datetime.now(UTC) - timedelta(days=1)
    account_id, generation = account.id, cleanup.generation

    async def verify(_self, actual_account, actual_generation, operation_id, owner_epoch):
        assert (actual_account, actual_generation) == (account_id, generation)
        assert operation_id is not None
        assert owner_epoch == 1
        return local_proof

    monkeypatch.setattr(linking.WhatsAppPersonalBridgeClient, "local_revocation_closed", verify)
    if not local_proof:
        with pytest.raises(ConflictError, match="awaiting local socket closure"):
            await service.erase_locally(ctx, confirmed=True)
        assert cleanup.auth_state_encrypted == "corrupt-synthetic-ciphertext"
        return
    result = await service.erase_locally(ctx, confirmed=True)
    await db.flush()
    await db.refresh(cleanup)
    assert result.unlink_status == "local_erased"
    assert cleanup.auth_state_encrypted is None
    assert cleanup.status == "local_erased"
    assert cleanup.generation == generation
    assert await cleanup_repo.owner_account(db, organization_id=org.id, user_id=owner.id) is None
    assert cleanup.local_erasure_verified_at is not None
    duplicate = await service.unlink(ctx)
    assert duplicate.state == "unlinked"
    assert duplicate.unlink_status == "local_erased"
    assert (await service.status(ctx)).state == "unlinked"
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.schemas.whatsapp_personal import WhatsAppPersonalWarnings

    org.whatsapp_personal_enabled = True
    monkeypatch.setattr(linking, "available_for_start", lambda: True)
    provisioned = SimpleNamespace(
        id=uuid4(), organization_id=org.id, authorization_generation=uuid4()
    )
    provision = AsyncMock(return_value=provisioned)
    monkeypatch.setattr(
        linking,
        "WhatsAppPersonalProvisioningService",
        lambda _: SimpleNamespace(provision=provision),
    )
    monkeypatch.setattr(linking, "enqueue", AsyncMock())
    warnings = WhatsAppPersonalWarnings(
        terms_and_number_ban_risk=True,
        full_server_device_access=True,
        unofficial_protocol_breakage=True,
    )
    await service.start(
        ctx, agent_id=uuid4(), consent_version=linking.CONSENT_VERSION, warnings=warnings
    )
    provision.assert_awaited_once()


async def test_verified_erasure_migration_round_trips_with_legacy_rows(db: AsyncSession):
    owner, org = await seed_member(db)
    legacy = WhatsAppPersonalCleanup(
        organization_id=org.id,
        owner_user_id=owner.id,
        account_id=uuid4(),
        generation=uuid4(),
        secret_key_version=1,
        status="local_erased",
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    db.add(legacy)
    await db.flush()

    def round_trip(session: Session) -> None:
        connection = session.connection()
        path = Path(__file__).parents[2] / "alembic/versions/0405_whatsapp_verified_erasure.py"
        spec = importlib.util.spec_from_file_location("whatsapp_verified_erasure_roundtrip", path)
        assert spec is not None and spec.loader is not None
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            migration.upgrade()
        value = connection.execute(
            text("SELECT local_erasure_verified_at FROM whatsapp_personal_cleanups WHERE id = :id"),
            {"id": legacy.id},
        ).scalar_one()
        assert value is None

    await db.run_sync(round_trip)


async def test_paused_start_loses_backend_admission_when_unlink_commits(
    db: AsyncSession, engine: AsyncEngine, monkeypatch
):
    import app.services.whatsapp_personal_linking as linking
    from app.core.exceptions import AuthorizationError
    from app.services.whatsapp_personal_bridge import WhatsAppPersonalBridgeService
    from app.worker.jobs import StartWhatsAppPersonal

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
    job = StartWhatsAppPersonal(
        account_id=account.id, organization_id=org.id, generation=account.authorization_generation
    )
    ctx = AuthContext(user_id=owner.id, organization_id=org.id, role="owner")
    await db.commit()
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def worker_db():
        async with factory() as session, session.begin():
            yield session

    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def paused_start(_self, account_id, generation):
        calls.append((account_id, generation))
        entered.set()
        await release.wait()

    monkeypatch.setattr(linking, "_worker_db_context", worker_db)
    monkeypatch.setattr(linking, "available_for_start", lambda: True)
    monkeypatch.setattr(linking.WhatsAppPersonalBridgeClient, "start", paused_start)
    monkeypatch.setattr(linking.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    task = asyncio.create_task(WhatsAppPersonalCleanupService().start(job))
    await asyncio.wait_for(entered.wait(), 5)
    try:
        async with factory() as unlink_db, unlink_db.begin():
            result = await WhatsAppPersonalLinkingService(unlink_db).unlink(ctx)
            assert result.state == "unlink_pending"
        async with factory() as callback_db:
            with pytest.raises(AuthorizationError):
                await WhatsAppPersonalBridgeService(callback_db).auth_state(
                    job.account_id, job.generation, {}
                )
        release.set()
        await asyncio.wait_for(task, 5)
        await WhatsAppPersonalCleanupService().start(job)
        assert calls == [(job.account_id, job.generation)]
    finally:
        release.set()
        if not task.done():
            await task


async def test_legacy_unverified_erasure_is_pending_and_retryable(db: AsyncSession):
    owner, org = await seed_member(db)
    legacy = WhatsAppPersonalCleanup(
        organization_id=org.id,
        owner_user_id=owner.id,
        account_id=uuid4(),
        generation=uuid4(),
        secret_key_version=1,
        status="local_erased",
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    db.add(legacy)
    await db.flush()
    ctx = AuthContext(user_id=owner.id, organization_id=org.id, role="owner")
    service = WhatsAppPersonalLinkingService(db)
    status = await service.status(ctx)
    assert status.state == "unlink_pending"
    assert status.unlink_status == "pending"
    result = await service.unlink(ctx)
    assert result.state == "unlink_pending"
    assert legacy.status == "pending"
    assert legacy.local_erasure_verified_at is None
    assert legacy.next_attempt_at is not None


async def test_expired_legacy_unverified_erasure_is_requeued(db: AsyncSession, monkeypatch):
    import app.services.whatsapp_personal_linking as linking

    owner, org = await seed_member(db)
    legacy = WhatsAppPersonalCleanup(
        organization_id=org.id,
        owner_user_id=owner.id,
        account_id=uuid4(),
        generation=uuid4(),
        secret_key_version=1,
        status="local_erased",
        expires_at=datetime.now(UTC) - timedelta(days=1),
    )
    db.add(legacy)
    await db.flush()

    @asynccontextmanager
    async def worker_db():
        yield db

    monkeypatch.setattr(linking, "_worker_db_context", worker_db)
    monkeypatch.setattr(linking.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    await WhatsAppPersonalCleanupService().sweep()
    assert legacy.status == "pending"
    assert legacy.local_erasure_verified_at is None
    assert legacy.expires_at > datetime.now(UTC)
    assert legacy.next_attempt_at is not None
