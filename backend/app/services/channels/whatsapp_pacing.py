"""Persist only replies the bridge definitively refused before a socket write."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.db.session import get_db_context
from app.services.background_jobs import enqueue
from app.worker.jobs import DEFERRED_WHATSAPP_REPLY, DeferredWhatsAppReply


async def defer_reply(
    *,
    organization_id: UUID,
    bot_id: UUID,
    generation: UUID,
    chat_id: str,
    reply_to: str,
    text: str,
    expires_at: datetime | None = None,
) -> bool:
    now = datetime.now(UTC)
    expiry = expires_at or now + timedelta(minutes=15)
    if expiry <= now:
        return False
    async with get_db_context() as db:
        job_id = await enqueue(
            db,
            DEFERRED_WHATSAPP_REPLY,
            DeferredWhatsAppReply(
                organization_id=organization_id,
                bot_id=bot_id,
                generation=generation,
                chat_id=chat_id,
                reply_to=reply_to,
                text=text,
                expires_at=expiry,
            ),
            organization_id=organization_id,
            run_after=now + timedelta(seconds=3),
        )
    return job_id is not None
