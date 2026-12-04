"""Atomic one-use request ID reservations shared by bridge API workers."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.whatsapp_bridge_request import WhatsAppBridgeRequest


async def reserve(
    db: AsyncSession, *, request_id: UUID, boot_id: UUID, account_id: UUID,
    generation: UUID, expires_at: datetime,
) -> bool:
    values = select(
        literal(request_id), literal(boot_id), literal(account_id),
        literal(generation), literal(expires_at),
    ).where(func.clock_timestamp() < expires_at)
    statement = (
        insert(WhatsAppBridgeRequest)
        .from_select(["request_id", "boot_id", "account_id", "generation", "expires_at"], values)
        .on_conflict_do_nothing(index_elements=[WhatsAppBridgeRequest.request_id])
        .returning(WhatsAppBridgeRequest.request_id)
    )
    return (await db.execute(statement)).scalar_one_or_none() is not None
