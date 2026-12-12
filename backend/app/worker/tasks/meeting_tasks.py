"""Calendar meeting detection, recordings and bots, run by the worker (#457)."""

import logging

from app.db.session import get_db_context
from app.services.meetings import MeetingService
from app.worker.jobs import MeetingBotJob, MeetingRecordingJob, Tick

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


async def transcribe_recording(job: MeetingRecordingJob) -> None:
    """Transcribe one uploaded recording (#457, slice 2)."""
    from app.services.meeting_recordings import transcribe_recording as transcribe

    await transcribe(job.recording_id, job.organization_id)


async def summarize_recording(job: MeetingRecordingJob) -> None:
    """Write one transcribed recording's minutes and file them."""
    from app.services.meeting_recordings import summarize_recording as summarize

    await summarize(job.recording_id, job.organization_id)


async def sweep_recording_retention() -> int:
    """Delete recording audio past its retention."""
    from app.services.meeting_recordings import sweep_recording_retention as sweep

    return await sweep()


async def settle_lost_recording(job: MeetingRecordingJob, reason: str) -> None:
    """A recording whose job ended for good without its handler ending it."""
    from app.services.meeting_recordings import settle_lost_recording as settle

    await settle(job, reason)


async def sweep_bots(tick: Tick) -> int:
    """Send every opted-in bot whose join time has come (#457, slice 3)."""
    from app.services.meeting_bots import sweep_due_bots

    sent = await sweep_due_bots()
    if sent:
        logger.info("Meeting bots sent: %d", sent)
    return sent


async def import_bot_recording(job: MeetingBotJob) -> None:
    """Import one bot's recording into the transcription pipeline."""
    from app.services.meeting_bots import import_recording

    await import_recording(job.bot_id, job.organization_id)


async def settle_lost_bot(job: MeetingBotJob, reason: str) -> None:
    """A bot import whose job ended for good without its handler ending it."""
    from app.services.meeting_bots import settle_lost_bot as settle

    await settle(job, reason)
