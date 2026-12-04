"""Coordinate signed bridge-owner registration under the database fence."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import whatsapp_bridge_owner
from app.repositories import whatsapp_bridge_request
from app.services.whatsapp_bridge_signed_request import SignedRequest


class WhatsAppBridgeOwnerService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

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
        return await whatsapp_bridge_request.reserve(
            self.db,
            request_id=envelope.request_id,
            boot_id=envelope.boot_id,
            account_id=envelope.account_id,
            generation=envelope.generation,
            expires_at=datetime.fromtimestamp(envelope.expires, UTC),
        )
