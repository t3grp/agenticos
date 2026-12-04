"""Synthetic personal replies remain bound to an admitted owner and inbound."""

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.clients import whatsapp_personal_bridge as client_module
from app.core.exceptions import AuthorizationError
from app.services.channels.base import OutgoingMessage
from app.services.channels.exceptions import ChannelNotConfigured
from app.services.channels.whatsapp_personal import WhatsAppPersonalAdapter
from app.services.whatsapp_personal_bridge import WhatsAppPersonalBridgeService

pytestmark = [pytest.mark.anyio, pytest.mark.security]


def marker(account, generation, org, owner):
    return json.dumps(
        {
            "version": 1,
            "account_id": str(account),
            "generation": str(generation),
            "organization_id": str(org),
            "owner_user_id": str(owner),
        }
    )


@pytest.mark.parametrize("token", ["legacy-random-marker", "{}", "[]", '{"version":1,"version":1}'])
async def test_legacy_or_malformed_routing_refuses(token):
    with pytest.raises(ChannelNotConfigured):
        await WhatsAppPersonalAdapter().send_message(
            token,
            OutgoingMessage(
                platform_chat_id="1@s.whatsapp.net", text="reply", reply_to_message_id="in"
            ),
        )


async def test_reply_rechecks_binding_and_sends_same_chat_once(monkeypatch):
    from app.db import session as sessions

    account_id, generation, org, owner = uuid4(), uuid4(), uuid4(), uuid4()
    row = SimpleNamespace(organization_id=org, owner_user_id=owner)
    get_account = AsyncMock(return_value=row)
    get_bot = AsyncMock()
    check_chat = AsyncMock()
    send = AsyncMock(return_value="synthetic-outbound")

    @asynccontextmanager
    async def db():
        yield object()

    monkeypatch.setattr(sessions, "get_worker_db_context", db)
    monkeypatch.setattr(WhatsAppPersonalBridgeService, "_account", get_account)
    monkeypatch.setattr(WhatsAppPersonalBridgeService, "_bot", get_bot)
    monkeypatch.setattr(WhatsAppPersonalBridgeService, "_check_chat", check_chat)
    monkeypatch.setattr(client_module.WhatsAppPersonalBridgeClient, "send", send)
    chat = "1@s.whatsapp.net"
    result = await WhatsAppPersonalAdapter().send_message(
        marker(account_id, generation, org, owner),
        OutgoingMessage(platform_chat_id=chat, text="synthetic reply", reply_to_message_id="in-1"),
    )
    assert result == "synthetic-outbound"
    get_account.assert_awaited_once_with(account_id, generation)
    check_chat.assert_awaited_once_with(row, chat, chat)
    send.assert_awaited_once_with(account_id, generation, chat, "in-1", "synthetic reply")


@pytest.mark.parametrize(
    "change", ["wrong_org", "wrong_owner", "revoked", "group", "first", "image"]
)
async def test_reply_refuses_before_sending(monkeypatch, change):
    from app.db import session as sessions

    account_id, generation, org, owner = uuid4(), uuid4(), uuid4(), uuid4()
    row = SimpleNamespace(
        organization_id=uuid4() if change == "wrong_org" else org,
        owner_user_id=uuid4() if change == "wrong_owner" else owner,
    )
    get_account = AsyncMock(
        side_effect=AuthorizationError(message="revoked") if change == "revoked" else None,
        return_value=row,
    )
    send = AsyncMock()

    @asynccontextmanager
    async def db():
        yield object()

    monkeypatch.setattr(sessions, "get_worker_db_context", db)
    monkeypatch.setattr(WhatsAppPersonalBridgeService, "_account", get_account)
    monkeypatch.setattr(WhatsAppPersonalBridgeService, "_bot", AsyncMock())
    monkeypatch.setattr(WhatsAppPersonalBridgeService, "_check_chat", AsyncMock())
    monkeypatch.setattr(client_module.WhatsAppPersonalBridgeClient, "send", send)
    message = OutgoingMessage(
        platform_chat_id="1@g.us" if change == "group" else "1@s.whatsapp.net",
        text="reply",
        reply_to_message_id=None if change == "first" else "in-1",
        image_png=b"image" if change == "image" else None,
    )
    with pytest.raises((ChannelNotConfigured, AuthorizationError)):
        await WhatsAppPersonalAdapter().send_message(
            marker(account_id, generation, org, owner), message
        )
    send.assert_not_awaited()


async def test_uncertain_send_is_submitted_once_and_never_retried(monkeypatch):
    account, generation, boot = uuid4(), uuid4(), uuid4()
    requests = []

    def reply(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"boot_id": str(boot)})
        raise httpx.ReadTimeout("synthetic timeout", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(client_module.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(client_module, "_DURABLE_START_FENCING_IMPLEMENTED", True)
    monkeypatch.setattr(client_module.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    monkeypatch.setattr(
        client_module.settings, "WHATSAPP_BRIDGE_SHARED_SECRET", SecretStr("x" * 32)
    )
    monkeypatch.setattr(client_module.settings, "WHATSAPP_PERSONAL_BRIDGE_URL", "https://127.0.0.1")
    monkeypatch.setattr(
        client_module.settings, "WHATSAPP_PERSONAL_BRIDGE_PRIVATE_HOSTS", {"127.0.0.1"}
    )
    with pytest.raises(client_module.WhatsAppPersonalBridgeError, match="send_unconfirmed"):
        await client_module.WhatsAppPersonalBridgeClient().send(
            account, generation, "1@s.whatsapp.net", "in-1", "reply"
        )
    assert [r.method for r in requests] == ["GET", "POST"]
    assert json.loads(requests[1].content)["boot_id"] == str(boot)
