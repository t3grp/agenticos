"""The signed-in person's Overview page.

Under `/me` because an Overview is always one person's: there is no view of anybody
else's, and nothing here reaches a chat its caller does not own.
"""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, status

from app.api.deps import Auth, OverviewSvc
from app.schemas.overview import (
    FollowUpSnooze,
    FollowUpStatusChoice,
    OverviewAgentUpdate,
    OverviewMove,
    OverviewRead,
)

router = APIRouter()


@router.get("", response_model=OverviewRead)
async def read_overview(service: OverviewSvc, ctx: Auth) -> Any:
    """The person's recent chats in their groups, and the chat they keep beside them."""
    return await service.read(ctx)


@router.post("/open", response_model=OverviewRead)
async def open_overview(service: OverviewSvc, ctx: Auth) -> Any:
    """Record that the page is open: starts the ongoing chat and looks for news."""
    return await service.open(ctx)


@router.put("/agent", response_model=OverviewRead)
async def choose_overview_agent(data: OverviewAgentUpdate, service: OverviewSvc, ctx: Auth) -> Any:
    """Choose which agent the person talks to on the page."""
    return await service.choose_agent(ctx, data.agent_id)


@router.put(
    "/chats/{conversation_id}/group", response_model=None, status_code=status.HTTP_204_NO_CONTENT
)
async def move_overview_chat(
    conversation_id: UUID, data: OverviewMove, service: OverviewSvc, ctx: Auth
) -> Any:
    """Move one of the person's chats to another group, where it stays."""
    await service.move(ctx, conversation_id, data.group_id)


@router.put(
    "/follow-ups/{follow_up_id}/status",
    response_model=None,
    status_code=status.HTTP_204_NO_CONTENT,
)
async def settle_follow_up(
    follow_up_id: UUID, data: FollowUpStatusChoice, service: OverviewSvc, ctx: Auth
) -> Any:
    """Mark something the person said they would do as done, dismiss it, or take that back."""
    await service.settle_follow_up(ctx, follow_up_id, data.status)


@router.put(
    "/follow-ups/{follow_up_id}/snooze",
    response_model=None,
    status_code=status.HTTP_204_NO_CONTENT,
)
async def snooze_follow_up(
    follow_up_id: UUID, data: FollowUpSnooze, service: OverviewSvc, ctx: Auth
) -> Any:
    """Check in about it again later."""
    await service.snooze_follow_up(ctx, follow_up_id, data.until)
