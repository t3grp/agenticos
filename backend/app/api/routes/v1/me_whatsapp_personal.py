"""Owner-controlled personal WhatsApp pairing and unlink."""

from typing import Any

from fastapi import APIRouter, Response, status

from app.api.deps import Auth, DBSession
from app.schemas.whatsapp_personal import (
    WhatsAppPersonalEraseAccepted,
    WhatsAppPersonalEraseRequest,
    WhatsAppPersonalQr,
    WhatsAppPersonalStart,
    WhatsAppPersonalStartAccepted,
    WhatsAppPersonalStatus,
    WhatsAppPersonalUnlinkAccepted,
)
from app.services.whatsapp_personal_linking import WhatsAppPersonalLinkingService

router = APIRouter()


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.get("", response_model=WhatsAppPersonalStatus)
async def status_me(response: Response, db: DBSession, ctx: Auth) -> Any:
    _no_store(response)
    return await WhatsAppPersonalLinkingService(db).status(ctx)


@router.post(
    "/start",
    response_model=WhatsAppPersonalStartAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_me(
    data: WhatsAppPersonalStart, response: Response, db: DBSession, ctx: Auth
) -> Any:
    _no_store(response)
    await WhatsAppPersonalLinkingService(db).start(
        ctx,
        agent_id=data.agent_id,
        consent_version=data.consent_version,
        warnings=data.accepted_warnings,
    )
    return WhatsAppPersonalStartAccepted()


@router.get("/qr", response_model=WhatsAppPersonalQr)
async def read_qr(response: Response, db: DBSession, ctx: Auth) -> Any:
    _no_store(response)
    return await WhatsAppPersonalLinkingService(db).qr(ctx)


@router.delete("", response_model=WhatsAppPersonalUnlinkAccepted)
async def unlink_me(response: Response, db: DBSession, ctx: Auth) -> Any:
    _no_store(response)
    return await WhatsAppPersonalLinkingService(db).unlink(ctx)


@router.post("/erase", response_model=WhatsAppPersonalEraseAccepted)
async def erase_me(
    data: WhatsAppPersonalEraseRequest, response: Response, db: DBSession, ctx: Auth
) -> Any:
    _no_store(response)
    return await WhatsAppPersonalLinkingService(db).erase_locally(
        ctx, confirmed=data.confirm_manual_device_removal
    )
