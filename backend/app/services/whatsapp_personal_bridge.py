"""Admission and owner-bound state for the internal WhatsApp bridge.

The caller authenticates the bridge before invoking these methods. Every callback
then revalidates the live organization, membership, account and generation.
"""

import json
import re
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthorizationError, BadRequestError
from app.core.vault import VaultScope, seal, unseal
from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount, WhatsAppPersonalState
from app.repositories import whatsapp_personal_bridge as bridge_repo

_JID = re.compile(r"[0-9]{1,20}@(s\.whatsapp\.net|lid)\Z")
_ERRORS = frozenset(
    {"state_write_failed", "callback_failed", "reconnect_failed", "bridge_unavailable"}
)


def _scope(account: WhatsAppPersonalAccount) -> VaultScope:
    return VaultScope.channel_account(
        organization_id=account.organization_id,
        account_id=account.id,
        owner_user_id=account.owner_user_id,
    )


def _open(account: WhatsAppPersonalAccount, ciphertext: str) -> str:
    return unseal(ciphertext, scope=_scope(account), key_version=account.secret_key_version)


class WhatsAppPersonalBridgeService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _account(self, account_id: UUID, generation: UUID) -> WhatsAppPersonalAccount:
        account = await bridge_repo.get_admitted(
            self.db, account_id=account_id, generation=generation
        )
        if account is None:
            raise AuthorizationError(message="Bridge account is not authorized")
        return account

    async def auth_state(
        self, account_id: UUID, generation: UUID, auth_state: dict[str, object]
    ) -> None:
        account = await self._account(account_id, generation)
        payload = json.dumps(auth_state, separators=(",", ":"), allow_nan=False)
        if len(payload.encode()) > 4 * 1024 * 1024:
            raise BadRequestError(message="Bridge state is too large")
        account.auth_state_encrypted = seal(
            payload, scope=_scope(account), key_version=account.secret_key_version
        ).ciphertext
        await self.db.flush()

    async def status(
        self,
        account_id: UUID,
        generation: UUID,
        state: str,
        qr: str | None = None,
        self_jid: str | None = None,
        error_code: str | None = None,
    ) -> None:
        account = await self._account(account_id, generation)
        if state not in {"pairing", "authenticated", "disconnected", "error"}:
            raise BadRequestError(message="Invalid bridge status")
        if state == "pairing":
            if not qr or len(qr.encode()) > 8192 or self_jid is not None or error_code is not None:
                raise BadRequestError(message="Invalid bridge status")
            account.pairing_qr_encrypted = seal(
                qr, scope=_scope(account), key_version=account.secret_key_version
            ).ciphertext
            account.pairing_qr_expires_at = datetime.now(UTC) + timedelta(seconds=60)
        else:
            if qr is not None or (state != "authenticated" and self_jid is not None):
                raise BadRequestError(message="Invalid bridge status")
            if state == "authenticated" and (not self_jid or not _JID.fullmatch(self_jid)):
                raise BadRequestError(message="Invalid bridge status")
            if (state == "error" and error_code not in _ERRORS) or (
                state != "error" and error_code is not None
            ):
                raise BadRequestError(message="Invalid bridge status")
            account.pairing_qr_encrypted = None
            account.pairing_qr_expires_at = None
        if state == "authenticated":
            if not account.auth_state_encrypted:
                raise AuthorizationError(message="Bridge account is not authorized")
            account.self_jid = self_jid
            account.linked_at = datetime.now(UTC)
        account.state = cast(WhatsAppPersonalState, state)
        account.last_error_code = error_code
        await self.db.flush()

    async def sessions(self) -> list[dict[str, object]]:
        accounts = await bridge_repo.list_admitted(self.db)
        result: list[dict[str, object]] = []
        for account in accounts:
            auth_state = (
                json.loads(_open(account, account.auth_state_encrypted))
                if account.auth_state_encrypted
                else None
            )
            allowed = (
                json.loads(_open(account, account.allowed_chats_encrypted))
                if account.allowed_chats_encrypted
                else []
            )
            if (auth_state is not None and not isinstance(auth_state, dict)) or (
                account.state == "authenticated" and auth_state is None
            ):
                raise AuthorizationError(message="Bridge session is invalid")
            if (
                not isinstance(allowed, list)
                or len(allowed) > 100
                or any(not isinstance(jid, str) or not _JID.fullmatch(jid) for jid in allowed)
            ):
                raise AuthorizationError(message="Bridge session is invalid")
            result.append(
                {
                    "account_id": str(account.id),
                    "generation": str(account.authorization_generation),
                    "auth_state": auth_state,
                    "allowed_chats": allowed,
                }
            )
        return result

    async def admit_message(self, account_id: UUID, generation: UUID) -> None:
        await self._account(account_id, generation)
        # No personal-channel adapter exists yet; acknowledging would silently lose a message.
        raise AuthorizationError(message="Personal channel message routing is unavailable")
