"""Calendar meeting detection, run by the worker (#457)."""

import logging

from app.db.session import get_db_context
from app.services.meetings import MeetingService
from app.worker.jobs import Tick

logger = logging.getLogger(__name__)


async def sync_meetings(tick: Tick) -> int:
    """Sync every opted-in calendar. Returns how many meetings were seen."""
    async with get_db_context() as db:
        result = await MeetingService(db).sweep()
    if result.synced_accounts or result.failed_accounts:
        logger.info(
            "Meeting sync: %d account(s) synced, %d failed, %d meeting(s)",
            result.synced_accounts,
            result.failed_accounts,
            result.meetings,
        )
    return result.meetings
