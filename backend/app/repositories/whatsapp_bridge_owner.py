"""Exclusive database fence for a single bridge ownership epoch."""

from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.whatsapp_bridge_owner import WhatsAppBridgeOwner


async def lock(db: AsyncSession) -> WhatsAppBridgeOwner:
    statement = select(WhatsAppBridgeOwner).where(WhatsAppBridgeOwner.id == 1).with_for_update()
    return (await db.execute(statement)).scalar_one()


async def register(db: AsyncSession, *, boot_id: UUID, expected_epoch: int) -> bool:
    # Zero is reserved for bootstrap control envelopes, never a live owner.
    if boot_id.int == 0:
        return False
    owner = await lock(db)
    if owner.epoch != expected_epoch or owner.boot_id == boot_id:
        return False
    # The owner lock serializes registration; the unique history is committed
    # atomically with the new epoch so an earlier boot cannot become owner again.
    inserted = await db.execute(
        text(
            "INSERT INTO whatsapp_bridge_boot_history (boot_id) VALUES (:boot_id) "
            "ON CONFLICT (boot_id) DO NOTHING RETURNING boot_id"
        ),
        {"boot_id": boot_id},
    )
    if inserted.scalar_one_or_none() is None:
        return False
    owner.epoch += 1
    owner.boot_id = boot_id
    await db.flush()
    return True
