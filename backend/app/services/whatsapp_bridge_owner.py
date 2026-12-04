"""Coordinate signed bridge-owner registration under the database fence."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import whatsapp_bridge_owner


class WhatsAppBridgeOwnerService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def epoch(self) -> int:
        return (await whatsapp_bridge_owner.lock(self.db)).epoch

    async def register(self, *, boot_id: UUID, expected_epoch: int) -> bool:
        return await whatsapp_bridge_owner.register(
            self.db, boot_id=boot_id, expected_epoch=expected_epoch
        )
