"""The signed-in person's detected meetings (#457).

Under `/me`, like watches: a meeting is read from one person's own calendar
and is theirs alone, so there is no view of anybody else's. Detection only -
nothing here joins or records.
"""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends

from app.api.deps import Auth, MeetingSvc, key_needs
from app.api.public_api import PUBLIC
from app.core.permissions import Perm
from app.schemas.meeting import (
    MeetingAccountRead,
    MeetingList,
    MeetingSettingsRead,
    MeetingSyncResult,
    MeetingSyncUpdate,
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
