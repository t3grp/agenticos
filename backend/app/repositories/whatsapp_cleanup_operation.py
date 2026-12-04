"""Durable cleanup attempts; uncertain attempts are never expired as proof."""

from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.whatsapp_cleanup_operation import WhatsAppCleanupOperation


async def create(
    db: AsyncSession,
    *,
    cleanup_id: UUID,
    account_id: UUID,
    generation: UUID,
    owner_epoch: int,
    kind: str,
) -> WhatsAppCleanupOperation:
    operation = WhatsAppCleanupOperation(
        id=uuid4(),
        cleanup_id=cleanup_id,
        account_id=account_id,
        generation=generation,
        owner_epoch=owner_epoch,
        kind=kind,
        state="pending",
    )
    db.add(operation)
    await db.flush()
    return operation


async def get(db: AsyncSession, *, operation_id: UUID) -> WhatsAppCleanupOperation | None:
    return await db.get(WhatsAppCleanupOperation, operation_id)


async def get_for_update(
    db: AsyncSession, *, operation_id: UUID
) -> WhatsAppCleanupOperation | None:
    statement = (
        select(WhatsAppCleanupOperation)
        .where(WhatsAppCleanupOperation.id == operation_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await db.execute(statement)).scalar_one_or_none()


async def has_unsettled_stop(db: AsyncSession, *, account_id: UUID, generation: UUID) -> bool:
    statement = (
        select(WhatsAppCleanupOperation.id)
        .where(
            WhatsAppCleanupOperation.account_id == account_id,
            WhatsAppCleanupOperation.generation == generation,
            WhatsAppCleanupOperation.kind == "stop",
            WhatsAppCleanupOperation.state != "settled",
        )
        .limit(1)
    )
    return (await db.execute(statement)).scalar_one_or_none() is not None


async def has_unsettled(db: AsyncSession, *, account_id: UUID, generation: UUID) -> bool:
    statement = (
        select(WhatsAppCleanupOperation.id)
        .where(
            WhatsAppCleanupOperation.account_id == account_id,
            WhatsAppCleanupOperation.generation == generation,
            WhatsAppCleanupOperation.state != "settled",
        )
        .limit(1)
    )
    return (await db.execute(statement)).scalar_one_or_none() is not None


async def has_unsettled_erase(db: AsyncSession, *, account_id: UUID, generation: UUID) -> bool:
    statement = (
        select(WhatsAppCleanupOperation.id)
        .where(
            WhatsAppCleanupOperation.account_id == account_id,
            WhatsAppCleanupOperation.generation == generation,
            WhatsAppCleanupOperation.kind == "erase",
            WhatsAppCleanupOperation.state != "settled",
        )
        .limit(1)
    )
    return (await db.execute(statement)).scalar_one_or_none() is not None


async def unsettled_erase_for_update(
    db: AsyncSession,
    *,
    account_id: UUID,
    generation: UUID,
) -> WhatsAppCleanupOperation | None:
    statement = (
        select(WhatsAppCleanupOperation)
        .where(
            WhatsAppCleanupOperation.account_id == account_id,
            WhatsAppCleanupOperation.generation == generation,
            WhatsAppCleanupOperation.kind == "erase",
            WhatsAppCleanupOperation.state != "settled",
        )
        .order_by(WhatsAppCleanupOperation.created_at, WhatsAppCleanupOperation.id)
        .limit(1)
        .with_for_update()
    )
    return (await db.execute(statement)).scalar_one_or_none()


async def unsettled_stop_for_update(
    db: AsyncSession,
    *,
    account_id: UUID,
    generation: UUID,
) -> WhatsAppCleanupOperation | None:
    statement = (
        select(WhatsAppCleanupOperation)
        .where(
            WhatsAppCleanupOperation.account_id == account_id,
            WhatsAppCleanupOperation.generation == generation,
            WhatsAppCleanupOperation.kind == "stop",
            WhatsAppCleanupOperation.state != "settled",
        )
        .order_by(WhatsAppCleanupOperation.created_at, WhatsAppCleanupOperation.id)
        .limit(1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await db.execute(statement)).scalar_one_or_none()
