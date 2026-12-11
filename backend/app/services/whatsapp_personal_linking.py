"""Owner consent, status and durable full unlink for personal WhatsApp."""

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.whatsapp_personal_bridge import (
    WhatsAppPersonalBridgeClient,
    WhatsAppPersonalBridgeError,
    available_for_start,
)
from app.core.audit import current_impersonator
from app.core.config import settings
from app.core.exceptions import (
    AuthorizationError,
    BadRequestError,
    ConfigurationError,
    ConflictError,
)
from app.core.permissions import AuthContext
from app.core.vault import VaultScope, unseal
from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount
from app.db.models.whatsapp_personal_cleanup import WhatsAppPersonalCleanup
from app.repositories import whatsapp_bridge_owner as owner_repo
from app.repositories import whatsapp_cleanup_operation as operation_repo
from app.repositories import whatsapp_personal_cleanup as cleanup_repo
from app.schemas.whatsapp_personal import WhatsAppPersonalState
from app.services.background_jobs import enqueue
from app.services.whatsapp_personal_provisioning import (
    CONSENT_VERSION,
    WhatsAppPersonalProvisioningService,
)
from app.worker.jobs import (
    START_WHATSAPP_PERSONAL,
    STOP_WHATSAPP_PERSONAL,
    StartWhatsAppPersonal,
    StopWhatsAppPersonal,
)

_CleanupView = Literal["unlink_pending", "unlink_failed", "manual_removal_required", "unlinked"]

_AUTH_RETENTION = timedelta(days=30)
_TOMBSTONE_RETENTION = timedelta(days=90)
_START_LEASE = timedelta(seconds=30)
_START_QUIET = timedelta(seconds=15)


def _human_session(ctx: AuthContext) -> UUID:
    """Require a signed-in human session, not a key, run, channel, or impersonation."""
    if (
        ctx.user_id is None
        or ctx.api_key_id is not None
        or ctx.key_scopes is not None
        or ctx.key_internal
        or ctx.source_run_id is not None
        or ctx.source_conversation_id is not None
        or ctx.channel_identity_id is not None
        or ctx.subject_is_publisher_fallback
        or ctx.fired_as_creator is not None
        or ctx.routine_id is not None
        or ctx.routine_source_policy_id is not None
        or ctx.routine_dispatch_id is not None
        or ctx.routine_activation_id is not None
        or ctx.is_impersonated
        or ctx.is_workflow
        or current_impersonator() is not None
    ):
        raise AuthorizationError(message="Personal WhatsApp needs your own signed-in session")
    return ctx.user_id


def _account_scope(account: WhatsAppPersonalAccount) -> VaultScope:
    return VaultScope.channel_account(
        organization_id=account.organization_id,
        account_id=account.id,
        owner_user_id=account.owner_user_id,
    )


class WhatsAppPersonalLinkingService:
    """Coordinate one owner's personal account in the active organization."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def _owner(self, ctx: AuthContext, *, lock: bool = False) -> tuple[UUID, bool]:
        user_id = _human_session(ctx)
        active, enabled = await cleanup_repo.owner_access(
            self.db,
            organization_id=ctx.organization_id,
            user_id=user_id,
            for_update=lock,
        )
        if not active:
            raise AuthorizationError(message="Personal WhatsApp is unavailable")
        return user_id, enabled

    async def status(self, ctx: AuthContext):
        """Return a redacted lifecycle summary without starting or revoking anything."""
        user_id, org_enabled = await self._owner(ctx)
        account = await cleanup_repo.owner_account(
            self.db, organization_id=ctx.organization_id, user_id=user_id
        )
        available = org_enabled and available_for_start()
        state: WhatsAppPersonalState
        if account is not None:
            if account.state == "disconnected":
                cleanup = await cleanup_repo.cleanup_for_generation(
                    self.db,
                    account_id=account.id,
                    generation=account.cleanup_generation or account.authorization_generation,
                )
                state = "failed" if cleanup is None else self._cleanup_state(cleanup.status)
                return self._status_read(available, state, cleanup, None)
            valid_qr = (
                account.pairing_qr_expires_at
                if account.pairing_qr_guard_ready is True
                and account.pairing_qr_encrypted is not None
                and account.pairing_qr_expires_at is not None
                and account.pairing_qr_expires_at > datetime.now(UTC)
                else None
            )
            if account.state == "pairing":
                if account.pairing_qr_guard_ready is not True:
                    state = "failed"
                else:
                    state = (
                        "pairing" if available and account.pairing_qr_sequence > 0 else "starting"
                    )
            elif account.state == "authenticated":
                state = "linked"
            else:
                state = "failed"
            return self._status_read(available, state, None, valid_qr)
        cleanup = await cleanup_repo.owner_cleanup(
            self.db, organization_id=ctx.organization_id, user_id=user_id
        )
        if cleanup is None:
            return self._status_read(available, "unlinked", None, None)
        return self._status_read(available, self._cleanup_state(cleanup.status), cleanup, None)

    @staticmethod
    def _cleanup_state(cleanup_status: str) -> _CleanupView:
        states: dict[str, _CleanupView] = {
            "pending": "unlink_pending",
            "failed": "unlink_failed",
            "manual_removal_required": "manual_removal_required",
            "local_erased": "unlinked",
        }
        return states[cleanup_status]

    @staticmethod
    def _status_read(available: bool, state: WhatsAppPersonalState, cleanup, qr_expires_at):
        from app.schemas.whatsapp_personal import WhatsAppPersonalStatus

        status_by_cleanup = "none" if cleanup is None else cleanup.status
        if status_by_cleanup == "local_erased" and cleanup.local_erasure_verified_at is None:
            status_by_cleanup = "pending"
            state = "unlink_pending"
        if status_by_cleanup not in {
            "none",
            "pending",
            "failed",
            "manual_removal_required",
            "local_erased",
        }:
            status_by_cleanup = "none"
        return WhatsAppPersonalStatus(
            available=available,
            state=state,
            consent_version=CONSENT_VERSION,
            qr_expires_at=qr_expires_at,
            unlink_status=status_by_cleanup,
            manual_removal_required=status_by_cleanup in {"failed", "manual_removal_required"},
        )

    async def start(
        self, ctx: AuthContext, *, agent_id: UUID, consent_version: str, warnings
    ) -> None:
        user_id, org_enabled = await self._owner(ctx, lock=True)
        if not org_enabled:
            raise ConflictError(message="Personal WhatsApp is disabled for this organization")
        if consent_version != CONSENT_VERSION or not warnings.all_accepted():
            raise BadRequestError(message="Accept all personal WhatsApp warnings to continue")
        if not available_for_start():
            raise ConfigurationError(
                message="Personal WhatsApp needs an enabled deployment gate and private HTTPS bridge"
            )
        account = await cleanup_repo.owner_account(
            self.db, organization_id=ctx.organization_id, user_id=user_id, for_update=True
        )
        cleanup = await cleanup_repo.owner_cleanup(
            self.db, organization_id=ctx.organization_id, user_id=user_id, for_update=True
        )
        if account is not None or (
            cleanup is not None
            and (cleanup.status != "local_erased" or cleanup.local_erasure_verified_at is None)
        ):
            raise ConflictError(
                message="Finish unlinking the current personal WhatsApp account first"
            )
        account = await WhatsAppPersonalProvisioningService(self.db).provision(
            ctx,
            agent_id=agent_id,
            consent_version=consent_version,
            consent_accepted=True,
        )
        await enqueue(
            self.db,
            START_WHATSAPP_PERSONAL,
            StartWhatsAppPersonal(
                account_id=account.id,
                organization_id=account.organization_id,
                generation=account.authorization_generation,
            ),
            organization_id=account.organization_id,
            dedupe_key=f"whatsapp-personal-start:{account.id}:{account.authorization_generation}",
            dedupe_active=True,
            concurrency_key=f"whatsapp-personal:{account.id}",
        )

    async def qr(self, ctx: AuthContext):
        """Read an unexpired QR once, only while both live gates remain enabled."""
        from app.schemas.whatsapp_personal import WhatsAppPersonalQr

        user_id, org_enabled = await self._owner(ctx, lock=True)
        if not org_enabled or not available_for_start():
            raise AuthorizationError(message="Personal WhatsApp pairing is unavailable")
        account = await cleanup_repo.owner_account(
            self.db, organization_id=ctx.organization_id, user_id=user_id, for_update=True
        )
        if (
            account is None
            or account.pairing_qr_guard_ready is not True
            or account.pairing_qr_digest is None
            or account.state != "pairing"
            or account.pairing_qr_encrypted is None
            or account.pairing_qr_expires_at is None
            or account.pairing_qr_expires_at <= datetime.now(UTC)
        ):
            raise ConflictError(message="A current pairing QR is not available")
        qr = unseal(
            account.pairing_qr_encrypted,
            scope=_account_scope(account),
            key_version=account.secret_key_version,
        )
        expires_at = account.pairing_qr_expires_at
        account.pairing_qr_encrypted = None
        account.pairing_qr_expires_at = None
        return WhatsAppPersonalQr(qr_code=qr, expires_at=expires_at)

    async def unlink(self, ctx: AuthContext):
        from app.schemas.whatsapp_personal import WhatsAppPersonalUnlinkAccepted

        user_id, _ = await self._owner(ctx, lock=True)
        account = await cleanup_repo.owner_account(
            self.db, organization_id=ctx.organization_id, user_id=user_id, for_update=True
        )
        if account is not None:
            cleanup = await self._begin_unlink(account)
        else:
            cleanup = await cleanup_repo.owner_cleanup(
                self.db,
                organization_id=ctx.organization_id,
                user_id=user_id,
                for_update=True,
            )
            if cleanup is not None and not (
                cleanup.status == "local_erased" and cleanup.local_erasure_verified_at is not None
            ):
                cleanup.status = "pending"
                cleanup.last_error_code = None
                cleanup.expires_at = max(cleanup.expires_at, datetime.now(UTC) + _AUTH_RETENTION)
                cleanup.next_attempt_at = max(
                    datetime.now(UTC),
                    (cleanup.start_lease_until + _START_QUIET)
                    if cleanup.start_lease_until is not None
                    else datetime.now(UTC),
                )
                await self._queue_stop(cleanup)
        state = "unlinked" if cleanup is None else self._cleanup_state(cleanup.status)
        unlink_status = "none" if cleanup is None else cleanup.status
        return WhatsAppPersonalUnlinkAccepted(
            state=state,
            unlink_status=unlink_status,
            manual_removal_required=unlink_status in {"failed", "manual_removal_required"},
        )

    async def erase_locally(self, ctx: AuthContext, *, confirmed: bool):
        """Lease the closure proof without holding account rows across HTTP."""
        user_id = _human_session(ctx)
        if not confirmed:
            raise BadRequestError(message="Confirm manual removal from WhatsApp Linked devices")
        async with _worker_db_context() as db:
            owner = await owner_repo.lock(db)
            if owner.boot_id is None:
                raise ConflictError(message="WhatsApp unlink is awaiting local socket closure")
            active, _ = await cleanup_repo.owner_access(
                db, organization_id=ctx.organization_id, user_id=user_id, for_update=True
            )
            if not active:
                raise AuthorizationError(message="Personal WhatsApp is unavailable")
            await cleanup_repo.owner_account(
                db, organization_id=ctx.organization_id, user_id=user_id, for_update=True
            )
            cleanup = await cleanup_repo.owner_cleanup(
                db, organization_id=ctx.organization_id, user_id=user_id, for_update=True
            )
            if cleanup is None or cleanup.status not in {
                "pending",
                "failed",
                "manual_removal_required",
            }:
                raise ConflictError(message="There is no pending WhatsApp cleanup to erase")
            if await operation_repo.has_unsettled_stop(
                db, account_id=cleanup.account_id, generation=cleanup.generation
            ):
                raise ConflictError(message="WhatsApp unlink is awaiting local socket closure")
            operation = await operation_repo.unsettled_erase_for_update(
                db, account_id=cleanup.account_id, generation=cleanup.generation
            )
            if operation is not None and (
                operation.cleanup_id != cleanup.id or operation.owner_epoch != owner.epoch
            ):
                raise ConflictError(message="WhatsApp unlink is awaiting local socket closure")
            if operation is None:
                operation = await operation_repo.create(
                    db,
                    cleanup_id=cleanup.id,
                    account_id=cleanup.account_id,
                    generation=cleanup.generation,
                    owner_epoch=owner.epoch,
                    kind="erase",
                )
            operation_id, cleanup_id = operation.id, cleanup.id
            account_id, generation, epoch = cleanup.account_id, cleanup.generation, owner.epoch
        try:
            locally_closed = await WhatsAppPersonalBridgeClient().local_revocation_closed(
                account_id, generation, operation_id, epoch
            )
        except WhatsAppPersonalBridgeError:
            locally_closed = False
        completed = False
        async with _worker_db_context() as db:
            owner = await owner_repo.lock(db)
            active, _ = await cleanup_repo.owner_access(
                db, organization_id=ctx.organization_id, user_id=user_id, for_update=True
            )
            account = await cleanup_repo.owner_account(
                db, organization_id=ctx.organization_id, user_id=user_id, for_update=True
            )
            cleanup = await cleanup_repo.cleanup_by_id(db, cleanup_id=cleanup_id, for_update=True)
            operation = await operation_repo.get_for_update(db, operation_id=operation_id)
            if operation is None:
                raise ConflictError(message="WhatsApp cleanup generation changed")
            if (
                operation.state == "settled"
                and cleanup is not None
                and cleanup.status == "local_erased"
                and cleanup.local_erasure_verified_at is not None
                and cleanup.account_id == account_id
                and cleanup.generation == generation
                and cleanup.owner_user_id == user_id
                and cleanup.organization_id == ctx.organization_id
                and active
                and owner.epoch == epoch
                and operation.owner_epoch == epoch
                and operation.cleanup_id == cleanup_id
                and operation.account_id == account_id
                and operation.generation == generation
                and operation.kind == "erase"
                and not await operation_repo.has_unsettled_stop(
                    db, account_id=account_id, generation=generation
                )
            ):
                completed = True
            elif operation.state == "settled":
                raise ConflictError(message="WhatsApp cleanup generation changed")
            else:
                operation.state = "uncertain"
            if (
                not completed
                and active
                and locally_closed
                and owner.epoch == epoch
                and operation.owner_epoch == epoch
                and operation.cleanup_id == cleanup_id
                and operation.account_id == account_id
                and operation.generation == generation
                and operation.kind == "erase"
                and cleanup is not None
                and cleanup.account_id == account_id
                and cleanup.generation == generation
                and cleanup.organization_id == ctx.organization_id
                and cleanup.owner_user_id == user_id
                and cleanup.status in {"pending", "failed", "manual_removal_required"}
                and not await operation_repo.has_unsettled_stop(
                    db, account_id=account_id, generation=generation
                )
            ):
                if account is not None and account.id == account_id:
                    if (
                        account.state != "disconnected"
                        or (account.cleanup_generation or account.authorization_generation)
                        != generation
                    ):
                        raise ConflictError(message="WhatsApp cleanup generation changed")
                    await WhatsAppPersonalLinkingService(db)._delete_account(account)
                    await db.refresh(cleanup)
                cleanup.auth_state_encrypted = None
                cleanup.status = "local_erased"
                cleanup.local_erasure_verified_at = datetime.now(UTC)
                cleanup.last_error_code = None
                cleanup.next_attempt_at = None
                cleanup.expires_at = datetime.now(UTC) + _TOMBSTONE_RETENTION
                operation.state = "settled"
                completed = True
        if not completed:
            raise ConflictError(message="WhatsApp unlink is awaiting local socket closure")
        from app.schemas.whatsapp_personal import WhatsAppPersonalEraseAccepted

        return WhatsAppPersonalEraseAccepted()

    async def _begin_unlink(
        self, account: WhatsAppPersonalAccount
    ) -> WhatsAppPersonalCleanup | None:
        generation = (
            account.cleanup_generation or account.authorization_generation
            if account.state == "disconnected"
            else account.authorization_generation
        )
        if account.state == "disconnected":
            existing = await cleanup_repo.cleanup_for_generation(
                self.db,
                account_id=account.id,
                generation=generation,
                for_update=True,
            )
            if existing is not None:
                # A legacy tombstone is not proof that the bridge revoked this generation.
                if (
                    existing.auth_state_encrypted is None
                    and account.auth_state_encrypted is not None
                ):
                    existing.auth_state_encrypted = account.auth_state_encrypted
                    existing.secret_key_version = account.secret_key_version
                existing.status = "pending"
                existing.last_error_code = None
                now = datetime.now(UTC)
                existing.next_attempt_at = max(
                    now,
                    existing.start_lease_until + _START_QUIET
                    if existing.start_lease_until is not None
                    else now,
                )
                existing.expires_at = max(existing.expires_at, datetime.now(UTC) + _AUTH_RETENTION)
                await self._queue_stop(existing)
                return existing
        cleanup = await cleanup_repo.cleanup_for_generation(
            self.db,
            account_id=account.id,
            generation=generation,
            for_update=True,
        )
        if cleanup is None:
            now = datetime.now(UTC)
            cleanup = WhatsAppPersonalCleanup(
                id=uuid4(),
                organization_id=account.organization_id,
                owner_user_id=account.owner_user_id,
                account_id=account.id,
                generation=generation,
                auth_state_encrypted=account.auth_state_encrypted,
                secret_key_version=account.secret_key_version,
                start_lease_until=account.bridge_start_lease_until,
                status="pending",
                attempt_count=0,
                next_attempt_at=max(
                    now,
                    account.bridge_start_lease_until + _START_QUIET
                    if account.bridge_start_lease_until is not None
                    else now,
                ),
                expires_at=now + _AUTH_RETENTION,
                last_error_code=None,
            )
            self.db.add(cleanup)
            await self.db.flush()
        elif cleanup.auth_state_encrypted is None and account.auth_state_encrypted is not None:
            cleanup.auth_state_encrypted = account.auth_state_encrypted
            cleanup.secret_key_version = account.secret_key_version
        bot = await cleanup_repo.bot_for_update(
            self.db, organization_id=account.organization_id, account_id=account.id
        )
        new_generation = uuid4()
        account.state = "disconnected"
        account.cleanup_generation = cleanup.generation
        account.authorization_generation = new_generation
        account.auth_state_encrypted = None
        account.allowed_chats_encrypted = None
        account.pairing_qr_encrypted = None
        account.pairing_qr_expires_at = None
        account.self_jid = None
        account.linked_at = None
        account.last_error_code = None
        if bot is not None:
            bot.is_active = False
            bot.authorization_generation = new_generation
        await cleanup_repo.invalidate_owner_records(self.db, account_id=account.id)
        cleanup.status = "pending"
        cleanup.last_error_code = None
        cleanup.expires_at = max(cleanup.expires_at, datetime.now(UTC) + _AUTH_RETENTION)
        cleanup.next_attempt_at = max(
            datetime.now(UTC),
            (cleanup.start_lease_until + _START_QUIET)
            if cleanup.start_lease_until is not None
            else datetime.now(UTC),
        )
        await self._queue_stop(cleanup)
        return cleanup

    async def _queue_stop(self, cleanup: WhatsAppPersonalCleanup) -> None:
        await enqueue(
            self.db,
            STOP_WHATSAPP_PERSONAL,
            StopWhatsAppPersonal(
                cleanup_id=cleanup.id,
                account_id=cleanup.account_id,
                organization_id=cleanup.organization_id,
                generation=cleanup.generation,
            ),
            organization_id=cleanup.organization_id,
            dedupe_key=f"whatsapp-personal-stop:{cleanup.id}",
            dedupe_active=True,
            concurrency_key=f"whatsapp-personal:{cleanup.account_id}",
            run_after=cleanup.next_attempt_at,
        )

    async def _delete_account(self, account: WhatsAppPersonalAccount) -> None:
        await cleanup_repo.delete_owner_records(self.db, account_id=account.id)
        await cleanup_repo.delete_account(
            self.db, organization_id=account.organization_id, account_id=account.id
        )

    async def prepare_owner_removal(self, *, organization_id: UUID, user_id: UUID) -> int:
        """Persist logout before membership or account cascades remove their rows."""
        accounts = await cleanup_repo.owner_accounts(
            self.db, organization_id=organization_id, user_id=user_id, for_update=True
        )
        for account in accounts:
            await self._begin_unlink(account)
            await self._delete_account(account)
        return len(accounts)

    async def prepare_organization_removal(self, *, organization_id: UUID) -> int:
        from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount

        result = await self.db.execute(
            select(WhatsAppPersonalAccount)
            .where(WhatsAppPersonalAccount.organization_id == organization_id)
            .with_for_update()
        )
        accounts = list(result.scalars().all())
        for account in accounts:
            await self._begin_unlink(account)
            await self._delete_account(account)
        return len(accounts)

    async def prepare_user_removal(self, *, user_id: UUID) -> int:
        from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount

        result = await self.db.execute(
            select(WhatsAppPersonalAccount)
            .where(WhatsAppPersonalAccount.owner_user_id == user_id)
            .with_for_update()
        )
        accounts = list(result.scalars().all())
        for account in accounts:
            await self._begin_unlink(account)
            await self._delete_account(account)
        return len(accounts)


class WhatsAppPersonalCleanupService:
    """Fenced bridge jobs and bounded retention for old logout generations."""

    def __init__(self) -> None:
        pass

    async def start(self, job: StartWhatsAppPersonal) -> None:
        async with _worker_db_context() as db:
            candidate = await cleanup_repo.account(
                db, organization_id=job.organization_id, account_id=job.account_id
            )
            if (
                candidate is None
                or candidate.authorization_generation != job.generation
                or candidate.state != "pairing"
            ):
                return
            active, enabled = await cleanup_repo.owner_access(
                db,
                organization_id=job.organization_id,
                user_id=candidate.owner_user_id,
                for_update=True,
            )
            account = await cleanup_repo.account_for_update(
                db, organization_id=job.organization_id, account_id=job.account_id
            )
            if (
                account is None
                or account.owner_user_id != candidate.owner_user_id
                or account.authorization_generation != job.generation
                or account.state != "pairing"
                or account.consent_at is None
                or not account.consent_version
            ):
                return
            bot = await cleanup_repo.bot_for_update(
                db, organization_id=job.organization_id, account_id=job.account_id
            )
            if (
                not active
                or not enabled
                or bot is None
                or not bot.is_active
                or not bot.webhook_mode
                or bot.authorization_generation != job.generation
                or not available_for_start()
            ):
                account.state = "error"
                account.last_error_code = "bridge_unavailable"
                return
            account.bridge_start_lease_until = datetime.now(UTC) + _START_LEASE
        try:
            await WhatsAppPersonalBridgeClient().start(job.account_id, job.generation)
        except WhatsAppPersonalBridgeError:
            async with _worker_db_context() as db:
                account = await cleanup_repo.account_for_update(
                    db, organization_id=job.organization_id, account_id=job.account_id
                )
                if account is not None and account.authorization_generation == job.generation:
                    account.state = "error"
                    account.last_error_code = "bridge_unavailable"
            raise RuntimeError("Personal WhatsApp bridge start failed") from None
        async with _worker_db_context() as db:
            account = await cleanup_repo.account_for_update(
                db, organization_id=job.organization_id, account_id=job.account_id
            )
            still_current = (
                account is not None
                and account.authorization_generation == job.generation
                and account.state in {"pairing", "authenticated"}
            )
            cleanup = await cleanup_repo.cleanup_for_generation(
                db, account_id=job.account_id, generation=job.generation, for_update=True
            )
        if (
            not still_current
            and cleanup is not None
            and (cleanup.next_attempt_at is None or cleanup.next_attempt_at <= datetime.now(UTC))
        ):
            # A revoke that committed during the HTTP call already queued the
            # same generation's stop. Compensate now; its durable retry remains
            # authoritative if the bridge cannot confirm logout.
            await self.stop(
                StopWhatsAppPersonal(
                    cleanup_id=cleanup.id,
                    account_id=cleanup.account_id,
                    organization_id=cleanup.organization_id,
                    generation=cleanup.generation,
                )
            )

    async def stop(self, job: StopWhatsAppPersonal) -> None:
        """Persist an attempt before HTTP; uncertain attempts keep the snapshot."""
        now = datetime.now(UTC)
        async with _worker_db_context() as db:
            owner = await owner_repo.lock(db)
            if owner.boot_id is None:
                return
            await cleanup_repo.account_for_update(
                db, organization_id=job.organization_id, account_id=job.account_id
            )
            cleanup = await cleanup_repo.cleanup_by_id(
                db, cleanup_id=job.cleanup_id, for_update=True
            )
            if (
                cleanup is None
                or cleanup.organization_id != job.organization_id
                or cleanup.account_id != job.account_id
                or cleanup.generation != job.generation
                or cleanup.status not in {"pending", "failed"}
                or (cleanup.next_attempt_at is not None and cleanup.next_attempt_at > now)
            ):
                return
            if await operation_repo.has_unsettled_erase(
                db, account_id=cleanup.account_id, generation=cleanup.generation
            ):
                return
            if cleanup.expires_at <= now:
                cleanup.expires_at = now + _TOMBSTONE_RETENTION
            operation = await operation_repo.unsettled_stop_for_update(
                db, account_id=cleanup.account_id, generation=cleanup.generation
            )
            if operation is not None and operation.cleanup_id != cleanup.id:
                return
            if operation is None:
                operation = await operation_repo.create(
                    db,
                    cleanup_id=cleanup.id,
                    account_id=cleanup.account_id,
                    generation=cleanup.generation,
                    owner_epoch=owner.epoch,
                    kind="stop",
                )
            else:
                # The current owner fences any older attempt. Rebinding is not
                # closure proof: the operation remains pending until a fresh proof.
                operation.owner_epoch = owner.epoch
            operation_id, epoch = operation.id, owner.epoch
            cleanup.attempt_count += 1
            cleanup.last_attempt_at = now
            cleanup.next_attempt_at = now + timedelta(
                seconds=min(60 * (2 ** min(cleanup.attempt_count, 8)), 21600)
            )
        try:
            client = WhatsAppPersonalBridgeClient()
            # A journal-owned bridge never restores a socket from saved state
            # for stop. Keep the snapshot encrypted across overlapping retries.
            confirmed = await client.stop(job.account_id, job.generation, None, operation_id, epoch)
            locally_closed = await client.local_revocation_closed(
                job.account_id, job.generation, operation_id, epoch
            )
        except WhatsAppPersonalBridgeError:
            confirmed, locally_closed = False, False
            error_code = "bridge_unavailable"
        else:
            error_code = "logout_unconfirmed"
        async with _worker_db_context() as db:
            owner = await owner_repo.lock(db)
            account = await cleanup_repo.account_for_update(
                db, organization_id=job.organization_id, account_id=job.account_id
            )
            cleanup = await cleanup_repo.cleanup_by_id(
                db, cleanup_id=job.cleanup_id, for_update=True
            )
            operation = await operation_repo.get_for_update(db, operation_id=operation_id)
            if operation is None:
                return
            if (
                cleanup is None
                or cleanup.organization_id != job.organization_id
                or cleanup.account_id != job.account_id
                or cleanup.generation != job.generation
                or operation.cleanup_id != job.cleanup_id
                or operation.account_id != job.account_id
                or operation.generation != job.generation
                or operation.owner_epoch != epoch
                or owner.epoch != epoch
                or operation.kind != "stop"
                or cleanup.status not in {"pending", "failed"}
            ):
                return
            if operation.state == "settled":
                return
            operation.state = "uncertain"
            if locally_closed:
                operation.state = "settled"
                await db.flush()
            if (
                confirmed
                and locally_closed
                and not await operation_repo.has_unsettled(
                    db, account_id=job.account_id, generation=job.generation
                )
            ):
                await self._drop_account_rows(db, cleanup, account)
                await db.delete(cleanup)
                return
            # A missing closure proof is still pending, not a completed or
            # manually resolvable cleanup. Keep the encrypted snapshot for retry.
            cleanup.status = "failed" if locally_closed else "pending"
            cleanup.last_error_code = error_code

    async def expire_auth_retention(self) -> None:
        """Erase expired snapshots without claiming the remote logout succeeded."""
        now = datetime.now(UTC)
        async with _worker_db_context() as db:
            for candidate in await cleanup_repo.auth_retention_due(
                db, cutoff=now - _AUTH_RETENTION
            ):
                account = await cleanup_repo.account_for_update(
                    db, organization_id=candidate.organization_id, account_id=candidate.account_id
                )
                current = await cleanup_repo.cleanup_by_id(
                    db, cleanup_id=candidate.id, for_update=True
                )
                if (
                    current is None
                    or current.created_at > now - _AUTH_RETENTION
                    or current.status not in {"pending", "failed"}
                    or current.auth_state_encrypted is None
                ):
                    continue
                current.auth_state_encrypted = None
                if (
                    account is not None
                    and account.state == "disconnected"
                    and (account.cleanup_generation or account.authorization_generation)
                    == current.generation
                ):
                    account.auth_state_encrypted = None
                current.status = "manual_removal_required"
                current.last_error_code = "logout_unconfirmed"
                current.next_attempt_at = None

    async def sweep(self) -> int:
        """Revoke accounts after opt-out and dispatch due stop jobs with backoff."""
        if not settings.WHATSAPP_PERSONAL_BRIDGE_ENABLED:
            return 0
        now = datetime.now(UTC)
        enqueued = 0
        async with _worker_db_context() as db:
            accounts = await cleanup_repo.accounts_for_sweep(db, disabled_orgs_only=True)
            linking = WhatsAppPersonalLinkingService(db)
            for account in accounts:
                await linking._begin_unlink(account)
                enqueued += 1
            for cleanup in await cleanup_repo.expired_cleanups(db, now=now):
                await cleanup_repo.account_for_update(
                    db,
                    organization_id=cleanup.organization_id,
                    account_id=cleanup.account_id,
                )
                current = await cleanup_repo.cleanup_by_id(
                    db, cleanup_id=cleanup.id, for_update=True
                )
                if current is None or current.expires_at > now:
                    continue
                if await operation_repo.has_unsettled(
                    db, account_id=current.account_id, generation=current.generation
                ):
                    current.expires_at = now + _TOMBSTONE_RETENTION
                    continue
                if current.status != "local_erased" or current.local_erasure_verified_at is None:
                    if current.status == "local_erased":
                        current.status = "pending"
                    current.expires_at = now + _TOMBSTONE_RETENTION
                    if current.next_attempt_at is None:
                        current.next_attempt_at = now
                else:
                    await db.delete(current)
            for cleanup in await cleanup_repo.due_cleanups(db, now=now):
                await linking._queue_stop(cleanup)
                enqueued += 1
        return enqueued

    async def _drop_account_rows(
        self,
        db: AsyncSession,
        cleanup: WhatsAppPersonalCleanup,
        account: WhatsAppPersonalAccount | None,
    ) -> None:
        if (
            account is not None
            and account.state == "disconnected"
            and (account.cleanup_generation or account.authorization_generation)
            == cleanup.generation
        ):
            await cleanup_repo.delete_owner_records(db, account_id=cleanup.account_id)
            await cleanup_repo.delete_account(
                db, organization_id=cleanup.organization_id, account_id=cleanup.account_id
            )


def _worker_db_context():
    from app.db.session import get_worker_db_context

    return get_worker_db_context()
