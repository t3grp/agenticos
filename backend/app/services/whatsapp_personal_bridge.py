"""Admission and owner-bound state for the internal WhatsApp bridge.

The caller authenticates the bridge before invoking these methods. Every callback
then revalidates the live organization, membership, account and generation.
"""

import hashlib
import hmac
import json
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.whatsapp_personal_bridge import available_for_start
from app.core.config import settings
from app.core.exceptions import AuthorizationError, BadRequestError, ConfigurationError
from app.core.vault import VaultScope, seal, unseal
from app.db.models.channel_bot import ChannelBot
from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount
from app.repositories import channel_bot as channel_bot_repo
from app.repositories import channel_identity as identity_repo
from app.repositories import member as member_repo
from app.repositories import whatsapp_cleanup_operation as operation_repo
from app.repositories import whatsapp_personal_bridge as bridge_repo
from app.repositories import whatsapp_personal_cleanup as cleanup_repo
from app.services.channels.whatsapp_personal import WhatsAppPersonalAdapter, direct_jid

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
        if not settings.WHATSAPP_PERSONAL_BRIDGE_ENABLED:
            raise AuthorizationError(message="Bridge account is not authorized")
        account = await bridge_repo.get_admitted(
            self.db, account_id=account_id, generation=generation
        )
        if account is None:
            raise AuthorizationError(message="Bridge account is not authorized")
        return account

    async def _bot(self, account: WhatsAppPersonalAccount) -> ChannelBot:
        bot = await channel_bot_repo.get_for_inbound(self.db, account.id)
        if (
            bot is None
            or not bot.is_active
            or not bot.webhook_mode
            or bot.platform != "whatsapp_personal"
            or bot.organization_id != account.organization_id
            or bot.authorization_generation != account.authorization_generation
        ):
            raise AuthorizationError(message="Bridge account is not authorized")
        return bot

    @staticmethod
    def _allowed(account: WhatsAppPersonalAccount) -> list[str]:
        allowed = (
            json.loads(_open(account, account.allowed_chats_encrypted))
            if account.allowed_chats_encrypted
            else []
        )
        if (
            not isinstance(allowed, list)
            or len(allowed) > 100
            or any(not isinstance(jid, str) or not direct_jid(jid) for jid in allowed)
        ):
            raise AuthorizationError(message="Bridge session is invalid")
        return allowed

    async def _check_chat(
        self, account: WhatsAppPersonalAccount, chat_id: str, sender_id: str
    ) -> None:
        if (
            account.state != "authenticated"
            or not account.self_jid
            or not direct_jid(chat_id)
            or sender_id != chat_id
            or (chat_id != account.self_jid and chat_id not in self._allowed(account))
        ):
            raise AuthorizationError(message="Bridge message is not authorized")
        identity = await identity_repo.get_by_platform_user(
            self.db, "whatsapp_personal", sender_id, server_url=str(account.id)
        )
        if chat_id == account.self_jid:
            if (
                identity is None
                or not identity.is_active
                or identity.user_id != account.owner_user_id
            ):
                raise AuthorizationError(message="Bridge message is not authorized")
        elif (
            identity is None
            or not identity.is_active
            or identity.user_id in (None, account.owner_user_id)
            or await member_repo.get_active(
                self.db, organization_id=account.organization_id, user_id=identity.user_id
            )
            is None
        ):
            raise AuthorizationError(message="Bridge message is not authorized")

    async def authorize_queued(
        self, account_id: UUID, generation: UUID, chat_id: str, sender_id: str
    ) -> None:
        account = await self._account(account_id, generation)
        await self._bot(account)
        await self._check_chat(account, chat_id, sender_id)

    async def auth_state(
        self, account_id: UUID, generation: UUID, auth_state: dict[str, JsonValue]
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
        *,
        qr_seq: int | None = None,
        qr_expires_at: int | None = None,
    ) -> None:
        account = await self._account(account_id, generation)
        if state not in {"pairing", "authenticated", "disconnected", "error"}:
            raise BadRequestError(message="Invalid bridge status")
        if state == "pairing":
            if (
                not qr
                or len(qr.encode()) > 8192
                or self_jid is not None
                or error_code is not None
                or type(qr_seq) is not int
                or not 1 <= qr_seq <= 9007199254740991
                or type(qr_expires_at) is not int
            ):
                raise BadRequestError(message="Invalid bridge status")
            if account.state != "pairing" or account.pairing_qr_guard_ready is not True:
                raise AuthorizationError(message="Bridge account is not authorized")
            digest = hashlib.sha256(qr.encode()).hexdigest()
            if qr_seq < account.pairing_qr_sequence:
                return
            if qr_seq == account.pairing_qr_sequence:
                if account.pairing_qr_digest and hmac.compare_digest(
                    account.pairing_qr_digest, digest
                ):
                    return
                raise AuthorizationError(message="Bridge pairing sequence conflict")
            try:
                expiry = datetime.fromtimestamp(qr_expires_at, UTC)
            except (
                OverflowError,
                OSError,
                ValueError,
            ):
                raise BadRequestError(message="Invalid bridge status") from None
            now = datetime.now(UTC)
            if expiry > now + timedelta(seconds=20):
                raise BadRequestError(message="Invalid bridge status")
            account.pairing_qr_sequence = qr_seq
            account.pairing_qr_digest = digest
            if expiry <= now:
                account.pairing_qr_encrypted = None
                account.pairing_qr_expires_at = None
            else:
                account.pairing_qr_encrypted = seal(
                    qr, scope=_scope(account), key_version=account.secret_key_version
                ).ciphertext
                account.pairing_qr_expires_at = expiry
        else:
            if (
                qr is not None
                or qr_seq is not None
                or qr_expires_at is not None
                or (state != "authenticated" and self_jid is not None)
            ):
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
            await self._bot(account)
            if account.self_jid is not None and account.self_jid != self_jid:
                raise AuthorizationError(message="Bridge account is not authorized")
            assert self_jid is not None
            identity = await identity_repo.get_or_create(
                self.db,
                platform="whatsapp_personal",
                platform_user_id=self_jid,
                server_url=str(account.id),
                user_id=account.owner_user_id,
            )
            if not identity.is_active or identity.user_id != account.owner_user_id:
                raise AuthorizationError(message="Bridge account is not authorized")
            account.self_jid = self_jid
            account.linked_at = datetime.now(UTC)
        account.state = state
        account.last_error_code = error_code
        await self.db.flush()

    async def recovery_candidates(self) -> list[dict[str, str]]:
        """List identifiers only; each candidate still needs a fresh admission."""
        if not settings.WHATSAPP_PERSONAL_BRIDGE_ENABLED or not available_for_start():
            return []
        accounts = await bridge_repo.list_recovery_candidates(self.db)
        return [
            {"account_id": str(account.id), "generation": str(account.authorization_generation)}
            for account in accounts
        ]

    async def recovery_admission(
        self, account_id: UUID, generation: UUID, boot_id: UUID, admission_id: UUID
    ) -> dict[str, object]:
        """Admit recovery under the owner/account locks and persist its start lease."""
        if not settings.WHATSAPP_PERSONAL_BRIDGE_ENABLED or not available_for_start():
            raise AuthorizationError(message="Bridge recovery is unavailable")
        account = await bridge_repo.recovery_candidate(
            self.db, account_id=account_id, generation=generation
        )
        if account is None or account.auth_state_encrypted is None:
            raise AuthorizationError(message="Bridge recovery is unavailable")
        await self._bot(account)
        if await cleanup_repo.cleanup_for_generation(
            self.db, account_id=account_id, generation=generation, for_update=True
        ) is not None or await operation_repo.has_unsettled_stop(
            self.db, account_id=account_id, generation=generation
        ):
            raise AuthorizationError(message="Bridge recovery is unavailable")
        try:
            auth = json.loads(_open(account, account.auth_state_encrypted))
            allowed = self._allowed(account)
        except (
            BadRequestError,
            ConfigurationError,
            ValueError,
            TypeError,
        ):
            raise AuthorizationError(message="Bridge recovery is unavailable") from None
        if not isinstance(auth, dict):
            raise AuthorizationError(message="Bridge recovery is unavailable")
        # Unlink copies this bound into cleanup and waits an additional quiet
        # period before stopping. Never shorten an already outstanding lease.
        lease_until = datetime.now(UTC) + timedelta(seconds=30)
        if (
            account.bridge_start_lease_until is None
            or account.bridge_start_lease_until < lease_until
        ):
            account.bridge_start_lease_until = lease_until
        await self.db.flush()
        return {
            "account_id": str(account.id),
            "generation": str(generation),
            "boot_id": str(boot_id),
            "admission_id": str(admission_id),
            "organization_id": str(account.organization_id),
            "owner_user_id": str(account.owner_user_id),
            "auth_state": auth,
            "allowed_chats": allowed,
        }

    async def sessions(self) -> list[dict[str, object]]:
        if not settings.WHATSAPP_PERSONAL_BRIDGE_ENABLED or not available_for_start():
            return []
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

    async def admit_message(
        self,
        account_id: UUID,
        generation: UUID,
        *,
        message_id: str,
        chat_id: str,
        sender_id: str,
        is_self_chat: bool,
        from_me: bool,
        text: str,
    ) -> None:
        account = await self._account(account_id, generation)
        bot = await self._bot(account)
        await self._check_chat(account, chat_id, sender_id)
        actual_self = chat_id == account.self_jid
        if is_self_chat != actual_self or from_me != actual_self:
            raise AuthorizationError(message="Bridge message is not authorized")
        incoming = WhatsAppPersonalAdapter().parse_incoming(
            {"message_id": message_id, "chat_id": chat_id, "sender_id": sender_id, "text": text},
            str(account.id),
        )
        if incoming is None:
            raise BadRequestError(message="Invalid bridge message")
        from app.services.channel_bot import ChannelBotService

        await ChannelBotService(self.db).queue_message(bot, incoming)
