"""Coordinate signed bridge-owner registration under the database fence."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import whatsapp_bridge_owner
from app.services.whatsapp_bridge_receipt import ReceiptSession, reserve_receipt
from app.services.whatsapp_bridge_signed_request import SignedRequest


class WhatsAppBridgeOwnerService:
    def __init__(
        self,
        db: AsyncSession,
        *,
        receipt_session: ReceiptSession,
    ) -> None:
        self.db = db
        self.receipt_session = receipt_session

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
        # Keep the owner lock in the caller until its transaction ends.  The
        # independent child touches only the receipt table and its own lock.
        return await reserve_receipt(envelope, self.receipt_session, self.db)
