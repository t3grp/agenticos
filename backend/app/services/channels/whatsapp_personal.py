"""Normalized personal WhatsApp messages from the authenticated bridge.

Outbound delivery is disabled until a separately reviewed bridge transport exists.
"""

import re
from typing import Any

from app.services.channels.base import ChannelAdapter, IncomingMessage, OutgoingMessage
from app.services.channels.exceptions import ChannelNotConfigured

_JID = re.compile(r"[0-9]{1,20}@(s\.whatsapp\.net|lid)\Z")


def direct_jid(value: str) -> bool:
    return bool(_JID.fullmatch(value))


class WhatsAppPersonalAdapter(ChannelAdapter):
    platform = "whatsapp_personal"

    async def send_message(self, bot_token: str, msg: OutgoingMessage) -> str | None:
        raise ChannelNotConfigured(message="Personal WhatsApp delivery is not enabled")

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
