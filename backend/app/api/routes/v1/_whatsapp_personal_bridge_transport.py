"""Transport helpers for authenticated WhatsApp Personal bridge callbacks."""

import asyncio
import secrets

from fastapi import Request
from pydantic import BaseModel, ValidationError

from app.core.config import settings
from app.core.exceptions import AuthenticationError, BadRequestError

_MAX_BODY = 4 * 1024 * 1024


def _authenticate(request: Request) -> None:
    if not settings.WHATSAPP_PERSONAL_BRIDGE_ENABLED:
        raise AuthenticationError(message="Bridge intake is disabled")
    secret = settings.WHATSAPP_BRIDGE_SHARED_SECRET.get_secret_value()
    supplied = request.headers.get("authorization", "")
    if len(secret.encode()) < 32 or not secrets.compare_digest(
        supplied.encode(), ("Bearer " + secret).encode()
    ):
        raise AuthenticationError(message="Invalid bridge credential")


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
    try:
        return model.model_validate_json(body)
    except ValidationError:
        raise BadRequestError(message="Invalid bridge payload") from None
