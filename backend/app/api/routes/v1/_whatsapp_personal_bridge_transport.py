"""Authenticated, one-use transport for private WhatsApp bridge callbacks."""

import asyncio
import json
from datetime import UTC, datetime
from typing import NoReturn
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AuthenticationError, BadRequestError
from app.services.whatsapp_bridge_owner import WhatsAppBridgeOwnerService
from app.services.whatsapp_bridge_receipt import ReceiptSession
from app.services.whatsapp_bridge_signed_request import SignedRequest, verify_signature

_MAX_BODY = 4 * 1024 * 1024
_ZERO = UUID(int=0)
# Readiness applies only behind the explicit staging deployment gate below.
_BOOT_REGISTRY_FENCING_READY = True
_BOOT_REGISTRATION_READY = True


def _invalid_request() -> NoReturn:
    raise ValueError


async def _authenticate(
    request: Request, db: AsyncSession, receipt_session: ReceiptSession, body: bytes = b""
) -> None:
    root = f"{settings.API_V1_STR}/channels/whatsapp-personal/bridge"
    bootstrap = (request.method, request.url.path) in {
        ("GET", f"{root}/owner-epoch"),
        ("POST", f"{root}/register-owner"),
    }
    if (
        not settings.WHATSAPP_PERSONAL_BRIDGE_ENABLED
        or settings.ENVIRONMENT != "staging"
        or not settings.WHATSAPP_PERSONAL_STAGING_ACTIVATION
        or (bootstrap and not _BOOT_REGISTRATION_READY)
        or (not bootstrap and not _BOOT_REGISTRY_FENCING_READY)
    ):
        raise AuthenticationError(message="Bridge intake is disabled")
    try:
        if request.url.query:
            _invalid_request()
        headers = request.headers
        envelope = SignedRequest(
            request_id=UUID(headers["x-bridge-request-id"]),
            boot_id=UUID(headers["x-bridge-boot-id"]),
            account_id=UUID(headers["x-bridge-account-id"]),
            generation=UUID(headers["x-bridge-generation"]),
            expires=int(headers["x-bridge-expires"]),
            signature=headers["x-bridge-signature"],
        )
        if request.method == "POST":
            data = json.loads(body)
            if (
                not isinstance(data, dict)
                or UUID(data["account_id"]) != envelope.account_id
                or UUID(data["generation"]) != envelope.generation
            ):
                _invalid_request()
            if "boot_id" in data and UUID(data["boot_id"]) != envelope.boot_id:
                _invalid_request()
        elif envelope.account_id != _ZERO or envelope.generation != _ZERO:
            _invalid_request()
        secret = settings.WHATSAPP_BRIDGE_SHARED_SECRET.get_secret_value()
        verify_signature(
            envelope=envelope,
            method=request.method,
            path=request.url.path,
            body=body,
            secret=secret.encode(),
            current_boot=envelope.boot_id,
            now=datetime.now(UTC),
        )
        # Hold the same owner row lock through reservation and the route's DB effects.
        owner = WhatsAppBridgeOwnerService(db, receipt_session=receipt_session)
        accepted = await owner.reserve_callback(envelope=envelope, bootstrap=bootstrap)
        if not accepted:
            _invalid_request()
        request.state.bridge_envelope = envelope
    except (
        KeyError,
        ValueError,
        TypeError,
        OverflowError,
    ):
        raise AuthenticationError(message="Invalid bridge request") from None


async def _body[ModelT: BaseModel](
    request: Request, model: type[ModelT], db: AsyncSession, receipt_session: ReceiptSession
) -> ModelT:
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
    await _authenticate(request, db, receipt_session, bytes(body))
    try:
        return model.model_validate_json(body)
    except ValidationError:
        raise BadRequestError(message="Invalid bridge payload") from None
