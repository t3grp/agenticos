"""Private bridge callbacks; never expose credential-bearing validation details."""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, JsonValue, StrictBool, StrictInt

from app.api.deps import DBSession
from app.api.routes.v1._whatsapp_personal_bridge_transport import _authenticate, _body
from app.core.exceptions import AuthorizationError
from app.services.whatsapp_bridge_control import consume_control
from app.services.whatsapp_bridge_owner import WhatsAppBridgeOwnerService
from app.services.whatsapp_bridge_receipt import ReceiptSession, get_receipt_session_factory
from app.services.whatsapp_bridge_signed_request import SignedRequest
from app.services.whatsapp_personal_bridge import WhatsAppPersonalBridgeService

router = APIRouter()
ReceiptFactory = Annotated[ReceiptSession, Depends(get_receipt_session_factory)]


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
    qr_seq: StrictInt | None = None
    qr_expires_at: StrictInt | None = None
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


class ControlAuthorization(Callback):
    boot_id: UUID
    method: str
    path: str
    body_digest: str
    request_id: UUID
    request_boot: UUID
    expires: int
    signature: str
    operation_id: UUID | None = None
    owner_epoch: int | None = None
    local_proof: StrictBool = False


class OwnerRegistration(Callback):
    boot_id: UUID
    expected_epoch: int


@router.get("/owner-epoch", response_model=None)
async def owner_epoch(
    request: Request, response: Response, db: DBSession, receipt: ReceiptFactory
) -> Any:
    await _authenticate(request, db, receipt)
    epoch = await WhatsAppBridgeOwnerService(db, receipt_session=receipt).epoch()
    response.headers["Cache-Control"] = "no-store"
    return {"epoch": epoch}


@router.post("/register-owner", response_model=None)
async def register_owner(request: Request, db: DBSession, receipt: ReceiptFactory) -> Any:
    data = await _body(request, OwnerRegistration, db, receipt)
    if data.account_id.int or data.generation.int or data.expected_epoch < 0:
        raise AuthorizationError(message="Bridge ownership unavailable")
    if not await WhatsAppBridgeOwnerService(db, receipt_session=receipt).register(
        boot_id=data.boot_id, expected_epoch=data.expected_epoch
    ):
        raise AuthorizationError(message="Bridge ownership unavailable")
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.post("/authorize-control", response_model=None)
async def authorize_control(request: Request, db: DBSession, receipt: ReceiptFactory) -> Any:
    data = await _body(request, ControlAuthorization, db, receipt)
    envelope = SignedRequest(
        request_id=data.request_id,
        boot_id=data.request_boot,
        account_id=data.account_id,
        generation=data.generation,
        expires=data.expires,
        signature=data.signature,
    )
    await consume_control(
        db,
        envelope=envelope,
        owner_boot=data.boot_id,
        method=data.method,
        path=data.path,
        body_digest=data.body_digest,
        operation_id=data.operation_id,
        owner_epoch=data.owner_epoch,
        local_proof=data.local_proof,
        receipt_session=receipt,
    )
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/sessions", response_model=None)
async def sessions(
    request: Request, response: Response, db: DBSession, receipt: ReceiptFactory
) -> Any:
    """Return only opted-in, current sessions to the authenticated bridge."""
    await _authenticate(request, db, receipt)
    response.headers["Cache-Control"] = "no-store"
    return {"accounts": await WhatsAppPersonalBridgeService(db).sessions()}


@router.get("/recovery-candidates", response_model=None)
async def recovery_candidates(
    request: Request, response: Response, db: DBSession, receipt: ReceiptFactory
) -> Any:
    await _authenticate(request, db, receipt)
    response.headers["Cache-Control"] = "no-store"
    return {"accounts": await WhatsAppPersonalBridgeService(db).recovery_candidates()}


@router.post("/recovery-admission", response_model=None)
async def recovery_admission(
    request: Request, response: Response, db: DBSession, receipt: ReceiptFactory
) -> Any:
    data = await _body(request, RecoveryAdmission, db, receipt)
    assert isinstance(data, RecoveryAdmission)
    response.headers["Cache-Control"] = "no-store"
    return await WhatsAppPersonalBridgeService(db).recovery_admission(
        data.account_id, data.generation, data.boot_id, data.admission_id
    )


@router.post("/auth-state", response_model=None)
async def auth_state(request: Request, db: DBSession, receipt: ReceiptFactory) -> Any:
    """Store the current account generation's encrypted socket state."""
    data = await _body(request, AuthState, db, receipt)
    assert isinstance(data, AuthState)
    await WhatsAppPersonalBridgeService(db).auth_state(
        data.account_id, data.generation, data.auth_state
    )
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.post("/status", response_model=None)
async def status(request: Request, db: DBSession, receipt: ReceiptFactory) -> Any:
    """Update the current account generation's pairing or connection status."""
    data = await _body(request, Status, db, receipt)
    assert isinstance(data, Status)
    await WhatsAppPersonalBridgeService(db).status(
        data.account_id,
        data.generation,
        data.state,
        data.qr,
        data.self_jid,
        data.error_code,
        qr_seq=data.qr_seq,
        qr_expires_at=data.qr_expires_at,
    )
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.post("/message", response_model=None)
async def message(request: Request, db: DBSession, receipt: ReceiptFactory) -> Any:
    """Admit an authenticated direct message to the owner-bound channel queue."""
    data = await _body(request, Message, db, receipt)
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
