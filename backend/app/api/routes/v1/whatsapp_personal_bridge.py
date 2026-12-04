"""Private bridge callbacks; never expose credential-bearing validation details."""

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, JsonValue, StrictBool

from app.api.deps import DBSession
from app.api.routes.v1._whatsapp_personal_bridge_transport import _authenticate, _body
from app.services.whatsapp_personal_bridge import WhatsAppPersonalBridgeService

router = APIRouter()


class Callback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: UUID
    generation: UUID


class RecoveryAdmission(Callback):
    boot_id: UUID
    admission_id: UUID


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


@router.get("/sessions", response_model=None)
async def sessions(request: Request, response: Response, db: DBSession) -> Any:
    """Return only opted-in, current sessions to the authenticated bridge."""
    _authenticate(request)
    response.headers["Cache-Control"] = "no-store"
    return {"accounts": await WhatsAppPersonalBridgeService(db).sessions()}


@router.get("/recovery-candidates", response_model=None)
async def recovery_candidates(request: Request, response: Response, db: DBSession) -> Any:
    _authenticate(request)
    response.headers["Cache-Control"] = "no-store"
    return {"accounts": await WhatsAppPersonalBridgeService(db).recovery_candidates()}


@router.post("/recovery-admission", response_model=None)
async def recovery_admission(request: Request, response: Response, db: DBSession) -> Any:
    _authenticate(request)
    data = await _body(request, RecoveryAdmission)
    assert isinstance(data, RecoveryAdmission)
    response.headers["Cache-Control"] = "no-store"
    return await WhatsAppPersonalBridgeService(db).recovery_admission(
        data.account_id, data.generation, data.boot_id, data.admission_id
    )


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
