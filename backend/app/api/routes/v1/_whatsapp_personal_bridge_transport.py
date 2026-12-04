"""Authenticated, one-use transport for private WhatsApp bridge callbacks."""

import asyncio
import json
from datetime import UTC, datetime
from uuid import UUID

import httpx
from fastapi import Request
from pydantic import BaseModel, ValidationError

from app.clients.whatsapp_personal_bridge import WhatsAppPersonalBridgeError, _boot_id, _origin
from app.core.config import settings
from app.core.exceptions import AuthenticationError, BadRequestError
from app.services.whatsapp_bridge_signed_request import (
    SignedRequest,
    consume_request,
    verify_signature,
)

_MAX_BODY = 4 * 1024 * 1024
_ZERO = UUID(int=0)
# Boot lookup and DB effects are not yet fenced by one database transaction.
_BOOT_REGISTRY_FENCING_READY = False


async def _authenticate(request: Request, body: bytes = b"") -> None:
    if not settings.WHATSAPP_PERSONAL_BRIDGE_ENABLED or not _BOOT_REGISTRY_FENCING_READY:
        raise AuthenticationError(message="Bridge intake is disabled")
    try:
        if request.url.query:
            raise ValueError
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
                raise ValueError
            if "boot_id" in data and UUID(data["boot_id"]) != envelope.boot_id:
                raise ValueError
        elif envelope.account_id != _ZERO or envelope.generation != _ZERO:
            raise ValueError
        secret = settings.WHATSAPP_BRIDGE_SHARED_SECRET.get_secret_value()
        verify_signature(
            envelope=envelope, method=request.method, path=request.url.path, body=body,
            secret=secret.encode(), current_boot=envelope.boot_id, now=datetime.now(UTC),
        )
        origin = _origin(starting=False)
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
            response = await client.get(
                f"{origin}/internal/v1/boot", headers={"Authorization": f"Bearer {secret}"}
            )
        current = _boot_id(response) if response.status_code == 200 else None
        if current is None:
            raise ValueError
        if UUID(current) != envelope.boot_id:
            raise ValueError
        await consume_request(envelope)
    except (
        KeyError, ValueError, TypeError, OverflowError, httpx.HTTPError,
        WhatsAppPersonalBridgeError,
    ):
        raise AuthenticationError(message="Invalid bridge request") from None


async def _body[ModelT: BaseModel](request: Request, model: type[ModelT]) -> ModelT:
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
    await _authenticate(request, bytes(body))
    try:
        return model.model_validate_json(body)
    except ValidationError:
        raise BadRequestError(message="Invalid bridge payload") from None
