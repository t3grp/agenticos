"""Normalized personal WhatsApp messages from the authenticated bridge.

Outbound delivery is gated by fresh admission and the private bridge.
"""

import json
import re
from typing import Any
from uuid import UUID

from app.services.channels.base import ChannelAdapter, IncomingMessage, OutgoingMessage
from app.services.channels.exceptions import ChannelNotConfigured

_JID = re.compile(r"[0-9]{1,20}@(s\.whatsapp\.net|lid)\Z")


def direct_jid(value: str) -> bool:
    return bool(_JID.fullmatch(value))


class _ObjectPairs(list):
    """Distinguish JSON objects from arrays while detecting duplicate keys."""


def _routing_claims(raw_token: str) -> tuple[UUID, UUID, UUID, UUID] | None:
    if len(raw_token) > 1024:
        return None
    try:
        pairs = json.loads(raw_token, object_pairs_hook=_ObjectPairs)
        if not isinstance(pairs, _ObjectPairs) or len(pairs) != 5:
            return None
        fields = dict(pairs)
        if (
            len(fields) != 5
            or set(fields)
            != {"version", "account_id", "generation", "organization_id", "owner_user_id"}
            or type(fields["version"]) is not int
            or fields["version"] != 1
        ):
            return None
        ids = []
        for key in ("account_id", "generation", "organization_id", "owner_user_id"):
            raw = fields[key]
            if not isinstance(raw, str):
                return None
            value = UUID(raw)
            if str(value) != raw:
                return None
            ids.append(value)
        return ids[0], ids[1], ids[2], ids[3]
    except ValueError, TypeError, KeyError:
        return None


class WhatsAppPersonalAdapter(ChannelAdapter):
    platform = "whatsapp_personal"

    async def send_message(self, bot_token: str, msg: OutgoingMessage) -> str | None:
        # The framework unseals this non-secret routing envelope before calling us.
        claims = _routing_claims(bot_token)
        if claims is None:
            raise ChannelNotConfigured(message="Personal WhatsApp routing is unavailable")
        account_id, generation, organization_id, owner_user_id = claims
        if (
            not direct_jid(msg.platform_chat_id)
            or not msg.reply_to_message_id
            or len(msg.reply_to_message_id) > 200
            or not msg.text.strip()
            or len(msg.text.encode()) > 16384
            or msg.image_png is not None
            or msg.attachments
        ):
            raise ChannelNotConfigured(message="Personal WhatsApp reply is unavailable")
        from app.clients.whatsapp_personal_bridge import WhatsAppPersonalBridgeClient
        from app.db.session import get_worker_db_context
        from app.services.whatsapp_personal_bridge import WhatsAppPersonalBridgeService

        async with get_worker_db_context() as db:
            service = WhatsAppPersonalBridgeService(db)
            account = await service._account(account_id, generation)
            if account.organization_id != organization_id or account.owner_user_id != owner_user_id:
                raise ChannelNotConfigured(message="Personal WhatsApp routing is unavailable")
            await service._bot(account)
            await service._check_chat(account, msg.platform_chat_id, msg.platform_chat_id)
        # Unlink can commit after this check. The bridge serializes the send
        # reservation with durable revoke, and closure stays pending until an
        # admitted in-flight write settles; database locks do not fence HTTP.
        return await WhatsAppPersonalBridgeClient().send(
            account_id, generation, msg.platform_chat_id, msg.reply_to_message_id, msg.text
        )

    async def start_polling(self, bot_id: str, bot_token: str) -> None:
        raise ChannelNotConfigured(message="Personal WhatsApp requires an authenticated bridge")

    async def stop_polling(self, bot_id: str) -> None:
        return

    async def register_webhook(self, bot_token: str, url: str, secret: str | None) -> bool:
        return False

    async def delete_webhook(self, bot_token: str) -> bool:
        return False

    def verify_webhook_signature(
        self, headers: dict[str, str], secret: str, body: str | None = None
    ) -> bool:
        # Bridge authentication happens before parsing, at the internal endpoint.
        return False

    def parse_incoming(self, raw_payload: dict[str, Any], bot_id: str) -> IncomingMessage | None:
        chat = raw_payload.get("chat_id")
        sender = raw_payload.get("sender_id")
        message_id = raw_payload.get("message_id")
        text = raw_payload.get("text")
        if (
            not isinstance(chat, str)
            or not direct_jid(chat)
            or not isinstance(sender, str)
            or sender != chat
            or not isinstance(message_id, str)
            or not 1 <= len(message_id) <= 200
            or not isinstance(text, str)
            or not text.strip()
            or len(text.encode()) > 16384
        ):
            return None
        return IncomingMessage(
            platform=self.platform,
            bot_id=bot_id,
            platform_user_id=sender,
            platform_chat_id=chat,
            chat_type="private",
            text=text,
            message_id=message_id,
        )
