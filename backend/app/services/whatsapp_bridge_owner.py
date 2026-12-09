"""Coordinate signed bridge-owner registration under the database fence."""

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_independent_db_context
from app.repositories import whatsapp_bridge_owner, whatsapp_bridge_request
from app.services.whatsapp_bridge_signed_request import SignedRequest

# Per-process limit only. Deployment-wide capacity still requires a reviewed
# worker count and database connection budget before the readiness gates open.
_receipt_slots = asyncio.BoundedSemaphore(4)


class WhatsAppBridgeOwnerService:
    def __init__(
        self,
        db: AsyncSession,
        *,
        receipt_session: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None,
    ) -> None:
        self.db = db
        self.receipt_session = receipt_session or get_independent_db_context

    async def epoch(self) -> int:
        return (await whatsapp_bridge_owner.lock(self.db)).epoch

    async def register(self, *, boot_id: UUID, expected_epoch: int) -> bool:
        return await whatsapp_bridge_owner.register(
            self.db, boot_id=boot_id, expected_epoch=expected_epoch
        )

    async def reserve_callback(self, *, envelope: SignedRequest, bootstrap: bool) -> bool:
        """Keep the owner lock in the caller's transaction through callback effects."""
        owner = await whatsapp_bridge_owner.lock(self.db)
        if not bootstrap and owner.boot_id != envelope.boot_id:
            return False
        # The owner fence stays in the caller's transaction.  The receipt has
        # its own connection and commits before validation or callback effects,
        # so a later rollback cannot make an accepted envelope reusable.
        # An error or uncertain commit must propagate without admitting effects.
        async with asyncio.timeout(0.1):
            await _receipt_slots.acquire()
        try:
            async with asyncio.timeout(5):
                async with self.receipt_session() as receipt_db:
                    await receipt_db.execute(text("SET LOCAL lock_timeout = '2s'"))
                    await receipt_db.execute(text("SET LOCAL statement_timeout = '4s'"))
                    accepted = await whatsapp_bridge_request.reserve(
                        receipt_db,
                        request_id=envelope.request_id,
                        boot_id=envelope.boot_id,
                        account_id=envelope.account_id,
                        generation=envelope.generation,
                        expires_at=datetime.fromtimestamp(envelope.expires, UTC),
                    )
        finally:
            _receipt_slots.release()
        return accepted
