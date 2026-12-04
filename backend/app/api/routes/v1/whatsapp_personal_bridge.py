"""Private bridge callbacks; never expose credential-bearing validation details."""

import asyncio
import secrets
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, JsonValue, StrictBool, ValidationError

from app.api.deps import DBSession
from app.core.config import settings
from app.core.exceptions import AuthenticationError, BadRequestError
from app.services.whatsapp_personal_bridge import WhatsAppPersonalBridgeService

router = APIRouter()
_MAX_BODY = 4 * 1024 * 1024


class Callback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: UUID
    generation: UUID


class AuthState(Callback):
    auth_state: dict[str, JsonValue]


class Status(Callback):
    state: Literal["pairing", "authenticated", "disconnected", "error"]
    qr: str | None = None
    self_jid: str | None = None
    error_code: (
        Literal["state_write_failed", "callback_failed", "reconnect_failed", "bridge_unavailable"]
        | None
    ) = None


class Message(Callback):
    message_id: str
    chat_id: str
    sender_id: str
    is_self_chat: StrictBool
    from_me: StrictBool
    text: str


def _authenticate(request: Request) -> None:
    if not settings.WHATSAPP_PERSONAL_BRIDGE_ENABLED:
        raise AuthenticationError(message="Bridge intake is disabled")
    secret = settings.WHATSAPP_BRIDGE_SHARED_SECRET.get_secret_value()
    supplied = request.headers.get("authorization", "")
    if len(secret.encode()) < 32 or not secrets.compare_digest(
        supplied.encode(), ("Bearer " + secret).encode()
    ):
        raise AuthenticationError(message="Invalid bridge credential")


async def _body(request: Request, model: type[Callback]) -> Callback:
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise BadRequestError(message="Invalid bridge payload")
    body = bytearray()
    try:
        async with asyncio.timeout(10):
            async for chunk in request.stream():
                if len(body) + len(chunk) > _MAX_BODY:
                    raise BadRequestError(message="Invalid bridge payload")
                body.extend(chunk)
    except TimeoutError:
        raise BadRequestError(message="Invalid bridge payload") from None
    try:
        return model.model_validate_json(body)
    except ValidationError:
        raise BadRequestError(message="Invalid bridge payload") from None


@router.get("/sessions", response_model=None)
async def sessions(request: Request, response: Response, db: DBSession) -> Any:
    """Return only opted-in, current sessions to the authenticated bridge."""
    _authenticate(request)
    response.headers["Cache-Control"] = "no-store"
    return {"accounts": await WhatsAppPersonalBridgeService(db).sessions()}


@router.post("/auth-state", response_model=None)
async def auth_state(request: Request, db: DBSession) -> Any:
    """Store the current account generation's encrypted socket state."""
    _authenticate(request)
    data = await _body(request, AuthState)
    assert isinstance(data, AuthState)
    await WhatsAppPersonalBridgeService(db).auth_state(
        data.account_id, data.generation, data.auth_state
    )
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.post("/status", response_model=None)
async def status(request: Request, db: DBSession) -> Any:
    """Update the current account generation's pairing or connection status."""
    _authenticate(request)
    data = await _body(request, Status)
    assert isinstance(data, Status)
    await WhatsAppPersonalBridgeService(db).status(
        data.account_id, data.generation, data.state, data.qr, data.self_jid, data.error_code
    )
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.post("/message", response_model=None)
async def message(request: Request, db: DBSession) -> Any:
    """Admit an authenticated direct message to the owner-bound channel queue."""
    _authenticate(request)
    data = await _body(request, Message)
    assert isinstance(data, Message)
    await WhatsAppPersonalBridgeService(db).admit_message(
        data.account_id,
        data.generation,
        message_id=data.message_id,
        chat_id=data.chat_id,
        sender_id=data.sender_id,
        is_self_chat=data.is_self_chat,
        from_me=data.from_me,
        text=data.text,
    )
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
