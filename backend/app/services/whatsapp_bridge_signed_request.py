"""Verification primitives for one-use, boot-bound bridge request envelopes.

Callers must obtain the current boot through the independently authenticated
bridge boundary, then consume the request before any external side effect.
"""

import hashlib
import hmac
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from app.core.exceptions import AuthenticationError
from app.db.session import async_session_maker
from app.repositories import whatsapp_bridge_request as request_repo

_SIGNATURE = re.compile(r"[0-9a-f]{64}\Z")
_MAX_LIFETIME_SECONDS = 60


@dataclass(frozen=True)
class SignedRequest:
    request_id: UUID
    boot_id: UUID
    account_id: UUID
    generation: UUID
    expires: int
    signature: str


def verify_signature(
    *,
    envelope: SignedRequest,
    method: str,
    path: str,
    body: bytes,
    secret: bytes,
    current_boot: UUID,
    now: datetime,
    body_digest: str | None = None,
) -> None:
    """Reject malformed, stale, misbound or incorrectly signed envelopes."""
    if (
        len(secret) < 32
        or method not in {"GET", "POST"}
        or not path.startswith("/")
        or any(c in path for c in "\r\n?#")
        or envelope.boot_id != current_boot
        or now.tzinfo is None
        or not _SIGNATURE.fullmatch(envelope.signature)
        or (body_digest is not None and not _SIGNATURE.fullmatch(body_digest))
    ):
        raise AuthenticationError(message="Invalid bridge request")
    now_seconds = int(now.timestamp())
    if not now_seconds < envelope.expires <= now_seconds + _MAX_LIFETIME_SECONDS:
        raise AuthenticationError(message="Invalid bridge request")
    canonical = "\n".join(
        (
            "whatsapp-bridge-v1",
            method,
            path,
            body_digest or hashlib.sha256(body).hexdigest(),
            str(envelope.expires),
            str(envelope.boot_id),
            str(envelope.account_id),
            str(envelope.generation),
            str(envelope.request_id),
        )
    ).encode("utf-8")
    expected = hmac.new(secret, canonical, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, envelope.signature):
        raise AuthenticationError(message="Invalid bridge request")


async def consume_request(envelope: SignedRequest) -> None:
    """Commit the reservation independently, including when later work fails."""
    async with async_session_maker.begin() as db:
        accepted = await request_repo.reserve(
            db,
            request_id=envelope.request_id,
            boot_id=envelope.boot_id,
            account_id=envelope.account_id,
            generation=envelope.generation,
            expires_at=datetime.fromtimestamp(envelope.expires, UTC),
        )
        if not accepted:
            raise AuthenticationError(message="Invalid bridge request")
