"""Verify and consume an authenticated bridge control request."""

import re
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AuthenticationError
from app.repositories import whatsapp_bridge_owner as owner_repo
from app.repositories import whatsapp_cleanup_operation as operation_repo
from app.repositories import whatsapp_personal_cleanup as cleanup_repo
from app.services.whatsapp_bridge_receipt import ReceiptSession, reserve_receipt
from app.services.whatsapp_bridge_signed_request import SignedRequest, verify_signature
from app.services.whatsapp_personal_bridge import WhatsAppPersonalBridgeService

_CONTROL_PATH = re.compile(
    r"/internal/v1/accounts/([a-f0-9-]{36})/(start|stop|send|recover|contacts)\Z"
)
_ZERO = UUID(int=0)


async def consume_control(
    db: AsyncSession,
    *,
    envelope: SignedRequest,
    owner_boot: UUID,
    method: str,
    path: str,
    body_digest: str,
    operation_id: UUID | None,
    owner_epoch: int | None,
    local_proof: bool,
    receipt_session: ReceiptSession,
) -> None:
    owner = await owner_repo.lock(db)
    if owner.boot_id != owner_boot:
        raise AuthenticationError(message="Invalid bridge request")
    operation: str | None = None
    if path == "/internal/v1/boot":
        if (
            method != "GET"
            or envelope.boot_id != _ZERO
            or envelope.account_id != _ZERO
            or envelope.generation != _ZERO
        ):
            raise AuthenticationError(message="Invalid bridge request")
        expected_boot = _ZERO
    else:
        match = _CONTROL_PATH.fullmatch(path)
        try:
            matches_account = match is not None and UUID(match.group(1)) == envelope.account_id
        except ValueError:
            matches_account = False
        if not matches_account or envelope.boot_id != owner_boot or match is None:
            raise AuthenticationError(message="Invalid bridge request")
        operation = match.group(2)
        if method != ("GET" if operation == "contacts" else "POST"):
            raise AuthenticationError(message="Invalid bridge request")
        expected_boot = owner_boot
    verify_signature(
        envelope=envelope,
        method=method,
        path=path,
        body=b"",
        body_digest=body_digest,
        secret=settings.WHATSAPP_BRIDGE_SHARED_SECRET.get_secret_value().encode(),
        current_boot=expected_boot,
        now=datetime.now(UTC),
    )
    # The outer ID is committed already. Consume the inner ID while holding
    # the owner fence and before acquiring account or cleanup locks.
    accepted = await reserve_receipt(envelope, receipt_session, db)
    if not accepted:
        raise AuthenticationError(message="Invalid bridge request")
    if operation is not None:
        if operation == "stop":
            if operation_id is None or owner_epoch != owner.epoch:
                raise AuthenticationError(message="Invalid bridge request")
            lease = await operation_repo.get(db, operation_id=operation_id)
            if lease is None:
                raise AuthenticationError(message="Invalid bridge request")
            cleanup = await cleanup_repo.cleanup_by_id(db, cleanup_id=lease.cleanup_id)
            if cleanup is None:
                raise AuthenticationError(message="Invalid bridge request")
            await cleanup_repo.account_for_update(
                db, organization_id=cleanup.organization_id, account_id=envelope.account_id
            )
            cleanup = await cleanup_repo.cleanup_by_id(
                db, cleanup_id=lease.cleanup_id, for_update=True
            )
            lease = await operation_repo.get_for_update(db, operation_id=operation_id)
            if (
                cleanup is None
                or lease is None
                or lease.owner_epoch != owner.epoch
                or lease.account_id != envelope.account_id
                or lease.generation != envelope.generation
                or cleanup.id != lease.cleanup_id
                or cleanup.account_id != envelope.account_id
                or cleanup.generation != envelope.generation
                or lease.state not in {"pending", "uncertain"}
                or cleanup.status not in {"pending", "failed", "manual_removal_required"}
                or (lease.kind != "stop" and not (local_proof and lease.kind == "erase"))
            ):
                raise AuthenticationError(message="Invalid bridge request")
        else:
            if operation_id is not None or owner_epoch is not None or local_proof:
                raise AuthenticationError(message="Invalid bridge request")
            service = WhatsAppPersonalBridgeService(db)
            account = await service._account(envelope.account_id, envelope.generation)
            await service._bot(account)
            cleanup = await cleanup_repo.cleanup_for_generation(
                db, account_id=envelope.account_id, generation=envelope.generation, for_update=True
            )
            # A cleanup tombstone means this generation must never start again.
            if cleanup is not None:
                raise AuthenticationError(message="Invalid bridge request")
            if await operation_repo.has_unsettled_stop(
                db, account_id=envelope.account_id, generation=envelope.generation
            ):
                raise AuthenticationError(message="Invalid bridge request")
