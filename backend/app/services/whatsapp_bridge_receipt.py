"""Bounded independent receipt transactions for bridge request IDs."""

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from app.db.session import get_independent_db_context
from app.repositories import whatsapp_bridge_request
from app.services.whatsapp_bridge_signed_request import SignedRequest

ReceiptSession = Callable[[], AbstractAsyncContextManager[AsyncSession]]

# Per process/event loop only; fleet capacity and connection headroom are gates.
_receipt_slots = asyncio.BoundedSemaphore(4)


def _engine(bind: AsyncEngine | AsyncConnection) -> AsyncEngine:
    """The engine behind a bind; a connection's engine, an engine itself."""
    return bind.engine if isinstance(bind, AsyncConnection) else bind


def get_receipt_session_factory() -> ReceiptSession:
    """Overridable dependency; synthetic environments must replace this factory."""
    return get_independent_db_context


async def reserve_receipt(
    envelope: SignedRequest, session_factory: ReceiptSession, parent: AsyncSession
) -> bool:
    """Return only after commit acknowledgement; errors admit no route effects."""
    async with asyncio.timeout(0.1):
        await _receipt_slots.acquire()
    try:
        async with asyncio.timeout(5):
            async with session_factory() as db:
                # Refuse a different configured database before this function's
                # SQL. An injected context can do work before yielding; URL
                # equality is not proof of physical isolation or pool independence.
                parent_bind = parent.bind
                child_bind = db.bind
                if (
                    db is parent
                    or parent_bind is None
                    or child_bind is None
                    or (parent_bind is child_bind and isinstance(child_bind, AsyncConnection))
                ):
                    raise RuntimeError("bridge_receipt_database_mismatch")
                parent_engine = _engine(parent_bind)
                child_engine = _engine(child_bind)
                if parent_engine.url != child_engine.url:
                    raise RuntimeError("bridge_receipt_database_mismatch")
                await db.execute(text("SET LOCAL lock_timeout = '2s'"))
                await db.execute(text("SET LOCAL statement_timeout = '4s'"))
                accepted = await whatsapp_bridge_request.reserve(
                    db,
                    request_id=envelope.request_id,
                    boot_id=envelope.boot_id,
                    account_id=envelope.account_id,
                    generation=envelope.generation,
                    expires_at=datetime.fromtimestamp(envelope.expires, UTC),
                )
        return accepted
    finally:
        _receipt_slots.release()
