"""The signed-in person's detected meetings and uploaded recordings (#457).

Under `/me`, like watches: a meeting is read from one person's own calendar
and is theirs alone, so there is no view of anybody else's. A recording is a
file the person made and uploads themselves, with their consent attestation.
A bot joins only a meeting its owner opted in, under the organization's bot
switch and provider account.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, UploadFile, status
from fastapi.responses import PlainTextResponse, StreamingResponse

from app.api.deps import Auth, MeetingBotSvc, MeetingRecordingSvc, MeetingSvc, key_needs
from app.api.public_api import PUBLIC
from app.core.permissions import Perm
from app.schemas.meeting import (
    BotSettingsRead,
    ConsentRecordList,
    LegalHoldUpdate,
    MeetingNoticeRead,
    MinutesMappingPreview,
    MinutesMappingPreviewRead,
    MinutesTableColumns,
    MinutesTableList,
    OptOutRead,
    BotSettingsUpdate,
    MeetingAccountRead,
    MeetingBotList,
    MeetingBotOptIn,
    MeetingBotRead,
    MeetingList,
    MeetingSettingsRead,
    MeetingSyncResult,
    MeetingSyncUpdate,
    RecordingDetail,
    RecordingList,
    RecordingRead,
    RecordingSettingsRead,
    RecordingSettingsUpdate,
    RecordingSharingUpdate,
)

router = APIRouter(dependencies=[PUBLIC, Depends(key_needs(Perm.AGENTS_RUN))])


@router.get("", response_model=MeetingList)
async def list_my_meetings(service: MeetingSvc, ctx: Auth) -> Any:
    """Upcoming meetings from the caller's opted-in calendars, soonest first."""
    items = await service.upcoming(ctx)
    return MeetingList(items=items, total=len(items))


@router.get("/settings", response_model=MeetingSettingsRead)
async def meeting_settings(service: MeetingSvc, ctx: Auth) -> Any:
    """Whether meetings are on here, and each calendar account's opt-in."""
    return await service.settings(ctx)


@router.put("/settings/{connection_id}", response_model=MeetingAccountRead)
async def set_meeting_sync(
    connection_id: UUID, data: MeetingSyncUpdate, service: MeetingSvc, ctx: Auth
) -> Any:
    """Opt one calendar account in (syncing at once) or out (deleting its meetings)."""
    return await service.set_sync(ctx, connection_id, is_enabled=data.is_enabled)


@router.post("/sync", response_model=MeetingSyncResult)
async def sync_my_meetings(service: MeetingSvc, ctx: Auth) -> Any:
    """Sync the caller's opted-in calendars now."""
    return await service.sync_mine(ctx)


@router.get("/recording-settings", response_model=RecordingSettingsRead)
async def recording_settings(service: MeetingRecordingSvc, ctx: Auth) -> Any:
    """Where minutes land, how long audio is kept, and whether transcription is set up."""
    return await service.settings(ctx)


@router.put("/recording-settings", response_model=RecordingSettingsRead)
async def update_recording_settings(
    data: RecordingSettingsUpdate, service: MeetingRecordingSvc, ctx: Auth
) -> Any:
    """Set the Minutes table, its column mapping and audio retention (Owner/Admin)."""
    return await service.update_settings(ctx, data)


@router.get("/minutes-tables", response_model=MinutesTableList)
async def minutes_tables(service: MeetingRecordingSvc, ctx: Auth) -> Any:
    """Tables minutes may be mapped into, for the mapping editor."""
    return await service.minutes_tables(ctx)


@router.get("/minutes-tables/{table_id}", response_model=MinutesTableColumns)
async def minutes_table_columns(
    table_id: UUID, service: MeetingRecordingSvc, ctx: Auth
) -> Any:
    """One table's columns, with the types a mapping is checked against."""
    return await service.minutes_table_columns(ctx, table_id)


@router.post("/minutes-mapping/preview", response_model=MinutesMappingPreviewRead)
async def preview_minutes_mapping(
    data: MinutesMappingPreview, service: MeetingRecordingSvc, ctx: Auth
) -> Any:
    """Check a proposed Minutes mapping and preview its synthetic record."""
    return await service.preview_mapping(ctx, data)


@router.post(
    "/recordings", response_model=RecordingRead, status_code=status.HTTP_202_ACCEPTED
)
async def upload_recording(
    service: MeetingRecordingSvc,
    ctx: Auth,
    file: UploadFile = File(...),
    consent_attested: bool = Form(False),
    title: str = Form(""),
    meeting_id: UUID | None = Form(None),
    meeting_at: datetime | None = Form(None),
) -> Any:
    """Upload a recording the caller made, attesting participants consented.

    Answers 202 with the recording queued for transcription; poll the list
    for its status. Refused without the attestation, when meetings are off,
    or when the organization has no speech-to-text pair with a usable key.
    """
    return await service.upload(
        ctx,
        filename=file.filename or "recording",
        content_type=file.content_type,
        source=file.file,
        consent_attested=consent_attested,
        title=title,
        meeting_id=meeting_id,
        meeting_at=meeting_at,
    )


@router.get("/recordings", response_model=RecordingList)
async def list_recordings(service: MeetingRecordingSvc, ctx: Auth) -> Any:
    """The caller's recordings, newest first, with their processing status."""
    items = await service.list_mine(ctx)
    return RecordingList(items=items, total=len(items))


@router.get("/recordings/{recording_id}", response_model=RecordingDetail)
async def get_recording(
    recording_id: UUID, service: MeetingRecordingSvc, ctx: Auth
) -> Any:
    """One of the caller's recordings, with its transcript and minutes."""
    return await service.get_mine(ctx, recording_id)


@router.post("/recordings/{recording_id}/retry", response_model=RecordingRead)
async def retry_recording(
    recording_id: UUID, service: MeetingRecordingSvc, ctx: Auth
) -> Any:
    """Queue the stage that failed, without redoing the stages that held."""
    return await service.retry(ctx, recording_id)


@router.get("/recordings/{recording_id}/download")
async def download_recording_audio(
    recording_id: UUID, service: MeetingRecordingSvc, ctx: Auth
) -> Any:
    """Download the audio, if the caller may read the recording."""
    stream, mime_type, filename = await service.download_audio(ctx, recording_id)
    safe = filename.replace('"', "").replace("\\", "").replace("/", "_")
    return StreamingResponse(
        stream,
        media_type=mime_type,
        headers={"Content-Disposition": f'attachment; filename="{safe}"'},
    )


@router.get("/recordings/{recording_id}/transcript")
async def download_recording_transcript(
    recording_id: UUID, service: MeetingRecordingSvc, ctx: Auth
) -> Any:
    """Download the transcript, if the caller may read the recording."""
    text, filename = await service.download_transcript(ctx, recording_id)
    return PlainTextResponse(
        text,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.put("/recordings/{recording_id}/sharing", response_model=RecordingRead)
async def update_recording_sharing(
    recording_id: UUID,
    data: RecordingSharingUpdate,
    service: MeetingRecordingSvc,
    ctx: Auth,
) -> Any:
    """Set who may read one recording. Its owner alone."""
    return await service.update_sharing(ctx, recording_id, data)


@router.put("/recordings/{recording_id}/legal-hold", response_model=RecordingRead)
async def set_recording_legal_hold(
    recording_id: UUID, data: LegalHoldUpdate, service: MeetingRecordingSvc, ctx: Auth
) -> Any:
    """Place or release a legal hold (Owner/Admin)."""
    return await service.set_legal_hold(ctx, recording_id, data)


@router.post("/recordings/{recording_id}/opt-out", response_model=OptOutRead)
async def opt_out_recording(
    recording_id: UUID, service: MeetingRecordingSvc, ctx: Auth
) -> Any:
    """An attendee excludes this recording; its content is deleted."""
    return await service.opt_out_recording(ctx, recording_id)


@router.post("/recordings/{recording_id}/delete-content", response_model=RecordingRead)
async def delete_recording_content(
    recording_id: UUID, service: MeetingRecordingSvc, ctx: Auth
) -> Any:
    """Delete audio, transcript and minutes now (delete-on-request)."""
    return await service.delete_content(ctx, recording_id)


@router.delete("/recordings/{recording_id}", response_model=RecordingRead)
async def delete_recording_audio(
    recording_id: UUID, service: MeetingRecordingSvc, ctx: Auth
) -> Any:
    """Delete the recording's audio now; its transcript and minutes stay."""
    return await service.delete_audio(ctx, recording_id)



@router.get("/bot-settings", response_model=BotSettingsRead)
async def bot_settings(service: MeetingBotSvc, ctx: Auth) -> Any:
    """The organization's meeting bot: provider, region, keys by reference."""
    return await service.settings(ctx)


@router.put("/bot-settings", response_model=BotSettingsRead)
async def update_bot_settings(
    data: BotSettingsUpdate, service: MeetingBotSvc, ctx: Auth
) -> Any:
    """Set the bot switch and provider account by vault reference (Owner/Admin)."""
    return await service.update_settings(ctx, data)


@router.get("/bots", response_model=MeetingBotList)
async def list_bots(service: MeetingBotSvc, ctx: Auth) -> Any:
    """The caller's meeting bots, latest join first, with their state."""
    items = await service.list_mine(ctx)
    return MeetingBotList(items=items, total=len(items))


@router.post(
    "/{meeting_id}/bot", response_model=MeetingBotRead, status_code=status.HTTP_201_CREATED
)
async def opt_in_bot(
    meeting_id: UUID, data: MeetingBotOptIn, service: MeetingBotSvc, ctx: Auth
) -> Any:
    """Send the bot to one of the caller's meetings, attesting consent.

    Refused without the attestation, while meetings or the bot are off, or
    until the provider account and speech to text are set up.
    """
    return await service.opt_in(ctx, meeting_id, consent_attested=data.consent_attested)


@router.delete("/bots/{bot_id}", response_model=MeetingBotRead)
async def cancel_bot(bot_id: UUID, service: MeetingBotSvc, ctx: Auth) -> Any:
    """Call one of the caller's bots off."""
    return await service.cancel(ctx, bot_id)


@router.get("/{meeting_id}/notice", response_model=MeetingNoticeRead)
async def meeting_notice(
    meeting_id: UUID, service: MeetingBotSvc, ctx: Auth
) -> Any:
    """The recording notice for one meeting, ready to send or copy."""
    return await service.notice(ctx, meeting_id)


@router.post("/{meeting_id}/opt-out", response_model=OptOutRead)
async def opt_out_meeting(
    meeting_id: UUID, service: MeetingBotSvc, ctx: Auth
) -> Any:
    """An attendee opts out: the bot leaves or never joins, recording excluded."""
    return await service.opt_out(ctx, meeting_id)


@router.delete("/{meeting_id}/opt-out", response_model=OptOutRead)
async def withdraw_meeting_opt_out(
    meeting_id: UUID, service: MeetingBotSvc, ctx: Auth
) -> Any:
    """The same attendee withdraws their opt-out."""
    return await service.withdraw_opt_out(ctx, meeting_id)


@router.get("/consent-records", response_model=ConsentRecordList)
async def consent_records(service: MeetingBotSvc, ctx: Auth) -> Any:
    """The organization's consent facts (Owner/Admin)."""
    return await service.consent_records(ctx)
