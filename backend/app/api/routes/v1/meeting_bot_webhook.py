"""The meeting-bot provider webhook (#457, slice 3).

The provider calls this route for bot lifecycle and recording events. The
organization id in the path names whose webhook secret verifies the Svix
signature; nothing in the body is read before that holds, and a bad
signature learns only that it was refused. Verified events are
acknowledged after the bot row and any import job commit, duplicates
included, so the provider stops retrying them.
"""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response

from app.services.meeting_bots import handle_webhook

router = APIRouter()

MAX_BODY_BYTES = 1_000_000
"""Lifecycle events are small; this bounds an unauthenticated POST."""


@router.post("/bot-webhook/{organization_id}", status_code=200, response_model=None)
async def meeting_bot_webhook(organization_id: UUID, request: Request) -> Any:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Payload too large")
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Payload too large")
    headers = {name.lower(): value for name, value in request.headers.items()}
    if not await handle_webhook(organization_id, headers=headers, body=body):
        raise HTTPException(status_code=403, detail="Forbidden")
    return Response(status_code=200)
