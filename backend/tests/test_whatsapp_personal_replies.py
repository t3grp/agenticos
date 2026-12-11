"""Synthetic personal replies remain bound to an admitted owner and inbound."""

import json
import ssl
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from app.clients import whatsapp_personal_bridge as client_module
from app.core.exceptions import AuthorizationError
from app.services.channels.base import OutgoingMessage
from app.services.channels.exceptions import ChannelNotConfigured
from app.services.channels.whatsapp_personal import WhatsAppPersonalAdapter
from app.services.whatsapp_personal_bridge import WhatsAppPersonalBridgeService

pytestmark = [pytest.mark.anyio, pytest.mark.security]


@pytest.fixture(autouse=True)
def staging_gate_enabled(monkeypatch):
    # The bridge client refuses to originate unless the staging pilot gate
    # passes; these synthetic protocol tests run behind that gate, not
    # around it. The gate itself is covered by the config tests.
    monkeypatch.setattr(client_module.settings, "WHATSAPP_STAGING_ENABLED", True)
    monkeypatch.setattr(client_module.settings, "WHATSAPP_PERSONAL_STAGING_ACTIVATION", True)
    monkeypatch.setattr(client_module.settings, "FRONTEND_URL", "https://agenticos.t3.group")
    monkeypatch.setattr(client_module.settings, "PUBLIC_BASE_URL", "https://agenticos-api.t3.group")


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
    monkeypatch.setattr(client_module, "_tls_context", ssl.create_default_context)
    monkeypatch.setattr(client_module.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(client_module, "_DURABLE_START_FENCING_IMPLEMENTED", True)
    monkeypatch.setattr(client_module.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    monkeypatch.setattr(
        type(client_module.settings), "whatsapp_bridge_secret", lambda self, direction: "x" * 32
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


@pytest.mark.parametrize("eventual", [True, False])
async def test_pacing_defers_only_definitely_unsubmitted_same_reply(monkeypatch, eventual):
    account, generation, boot = uuid4(), uuid4(), uuid4()
    requests = []

    def reply(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"boot_id": str(boot)})
        posts = sum(item.method == "POST" for item in requests)
        if eventual and posts == 2:
            return httpx.Response(200, json={"message_id": "synthetic-out"})
        return httpx.Response(429, json={"error": "request_failed"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(client_module, "_tls_context", ssl.create_default_context)
    monkeypatch.setattr(client_module.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(client_module.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(client_module, "_DURABLE_START_FENCING_IMPLEMENTED", True)
    monkeypatch.setattr(client_module.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    monkeypatch.setattr(
        type(client_module.settings), "whatsapp_bridge_secret", lambda self, direction: "x" * 32
    )
    monkeypatch.setattr(client_module.settings, "WHATSAPP_PERSONAL_BRIDGE_URL", "https://127.0.0.1")
    monkeypatch.setattr(
        client_module.settings, "WHATSAPP_PERSONAL_BRIDGE_PRIVATE_HOSTS", {"127.0.0.1"}
    )
    service = client_module.WhatsAppPersonalBridgeClient()
    if eventual:
        assert (
            await service.send(account, generation, "1@s.whatsapp.net", "in-1", "reply")
            == "synthetic-out"
        )
    else:
        with pytest.raises(client_module.WhatsAppPersonalBridgeError, match="send_rate_limited"):
            await service.send(account, generation, "1@s.whatsapp.net", "in-1", "reply")
    posts = [json.loads(item.content) for item in requests if item.method == "POST"]
    assert len(posts) == (2 if eventual else 4)
    assert all(item == posts[0] for item in posts)


async def test_reply_failure_log_does_not_expose_chat_or_exception(monkeypatch, caplog):
    from app.services.channels import router
    from app.services.channels.base import IncomingMessage

    chat = "123456789@s.whatsapp.net"
    adapter = SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError(chat)))
    monkeypatch.setattr(router, "get_adapter", lambda platform: adapter)
    monkeypatch.setattr(router, "unseal_bot_token", lambda bot: "synthetic")
    incoming = IncomingMessage(
        platform="whatsapp_personal",
        bot_id=str(uuid4()),
        platform_user_id=chat,
        platform_chat_id=chat,
        chat_type="private",
        text="hello",
        message_id="in-1",
    )
    assert not await router.ChannelMessageRouter()._send_reply(SimpleNamespace(), incoming, "reply")
    assert chat not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


@pytest.mark.parametrize("code", ["send_rate_limited", "send_unconfirmed"])
async def test_router_defers_only_definite_pacing(monkeypatch, code):
    from app.services.channels import router, whatsapp_pacing
    from app.services.channels.base import IncomingMessage
    from app.services.channels.reply_receipts import RequiredReply, required_reply

    account, org, generation = uuid4(), uuid4(), uuid4()
    bot = SimpleNamespace(id=account, organization_id=org, authorization_generation=generation)
    incoming = IncomingMessage(
        platform="whatsapp_personal",
        bot_id=str(account),
        platform_user_id="1@s.whatsapp.net",
        platform_chat_id="1@s.whatsapp.net",
        chat_type="private",
        text="hello",
        message_id="in-1",
    )
    adapter = SimpleNamespace(
        send_message=AsyncMock(side_effect=client_module.WhatsAppPersonalBridgeError(code))
    )
    defer = AsyncMock(return_value=True)
    monkeypatch.setattr(router, "get_adapter", lambda _: adapter)
    monkeypatch.setattr(router, "unseal_bot_token", lambda _: "synthetic")
    monkeypatch.setattr(whatsapp_pacing, "defer_reply", defer)
    receipt = RequiredReply(AsyncMock(), bot, incoming)
    with required_reply(receipt):
        sent = await router.ChannelMessageRouter()._send_reply(bot, incoming, "answer")
    assert sent is (code == "send_rate_limited")
    assert receipt.deferred is (code == "send_rate_limited")
    if code == "send_rate_limited":
        defer.assert_awaited_once_with(
            organization_id=org,
            bot_id=account,
            generation=generation,
            chat_id="1@s.whatsapp.net",
            reply_to="in-1",
            text="answer",
        )
    else:
        defer.assert_not_awaited()


@pytest.mark.parametrize("code", ["send_rate_limited", "send_unconfirmed"])
async def test_deferred_worker_requeues_only_known_prewrite_pacing(monkeypatch, code):
    from datetime import UTC, datetime, timedelta

    from app.repositories import channel_bot_repo
    from app.services import channel_bot
    from app.services.channels import whatsapp_pacing
    from app.worker.jobs import DeferredWhatsAppReply
    from app.worker.tasks import channel_tasks

    account, org, generation = uuid4(), uuid4(), uuid4()
    job = DeferredWhatsAppReply(
        organization_id=org,
        bot_id=account,
        generation=generation,
        chat_id="1@s.whatsapp.net",
        reply_to="in-1",
        text="answer",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    bot = SimpleNamespace(
        id=account,
        organization_id=org,
        authorization_generation=generation,
        is_active=True,
        platform="whatsapp_personal",
    )

    @asynccontextmanager
    async def db():
        yield object()

    defer = AsyncMock(return_value=True)
    monkeypatch.setattr(channel_tasks, "get_db_context", db)
    monkeypatch.setattr(channel_bot_repo, "get_for_inbound", AsyncMock(return_value=bot))
    monkeypatch.setattr(channel_bot, "unseal_bot_token", lambda _: "synthetic")
    monkeypatch.setattr(whatsapp_pacing, "defer_reply", defer)
    monkeypatch.setattr(
        WhatsAppPersonalAdapter,
        "send_message",
        AsyncMock(side_effect=client_module.WhatsAppPersonalBridgeError(code)),
    )
    if code == "send_rate_limited":
        await channel_tasks.deliver_deferred_whatsapp_reply(job)
        defer.assert_awaited_once_with(
            organization_id=org,
            bot_id=account,
            generation=generation,
            chat_id=job.chat_id,
            reply_to=job.reply_to,
            text=job.text,
            expires_at=job.expires_at,
        )
    else:
        with pytest.raises(client_module.WhatsAppPersonalBridgeError, match="send_unconfirmed"):
            await channel_tasks.deliver_deferred_whatsapp_reply(job)
        defer.assert_not_awaited()


@pytest.mark.parametrize("outcome", ["expired", "refused", "submitted", "rate_limited_undeferred"])
async def test_deferred_worker_reports_each_terminal_outcome(monkeypatch, outcome):
    from datetime import UTC, datetime, timedelta

    from app.repositories import channel_bot_repo
    from app.services import channel_bot
    from app.services.channels import whatsapp_pacing
    from app.worker.jobs import DeferredWhatsAppReply
    from app.worker.tasks import channel_tasks

    account, org, generation = uuid4(), uuid4(), uuid4()
    job = DeferredWhatsAppReply(
        organization_id=org,
        bot_id=account,
        generation=generation,
        chat_id="1@s.whatsapp.net",
        reply_to="in-1",
        text="answer",
        expires_at=datetime.now(UTC)
        + (timedelta(minutes=-1) if outcome == "expired" else timedelta(minutes=5)),
    )
    bot = SimpleNamespace(
        id=account,
        organization_id=org,
        authorization_generation=generation,
        is_active=outcome != "refused",
        platform="whatsapp_personal",
    )

    @asynccontextmanager
    async def db():
        yield object()

    get_bot = AsyncMock(return_value=bot)
    # A successor could not be saved, so the pacing refusal must surface
    # rather than the reply being reported as safely deferred.
    defer = AsyncMock(return_value=False)
    send = AsyncMock(
        return_value="synthetic-outbound",
        side_effect=(
            client_module.WhatsAppPersonalBridgeError("send_rate_limited")
            if outcome == "rate_limited_undeferred"
            else None
        ),
    )
    monkeypatch.setattr(channel_tasks, "get_db_context", db)
    monkeypatch.setattr(channel_bot_repo, "get_for_inbound", get_bot)
    monkeypatch.setattr(channel_bot, "unseal_bot_token", lambda _: "synthetic")
    monkeypatch.setattr(whatsapp_pacing, "defer_reply", defer)
    monkeypatch.setattr(WhatsAppPersonalAdapter, "send_message", send)

    if outcome == "rate_limited_undeferred":
        with pytest.raises(client_module.WhatsAppPersonalBridgeError, match="send_rate_limited"):
            await channel_tasks.deliver_deferred_whatsapp_reply(job)
        defer.assert_awaited_once()
        return

    result = await channel_tasks.deliver_deferred_whatsapp_reply(job)
    assert result.delivery == outcome
    if outcome == "expired":
        get_bot.assert_not_awaited()
        send.assert_not_awaited()
    elif outcome == "refused":
        send.assert_not_awaited()
    else:
        sent_token, message = send.await_args.args
        assert sent_token == "synthetic"
        assert (message.platform_chat_id, message.text, message.reply_to_message_id) == (
            job.chat_id,
            job.text,
            job.reply_to,
        )


async def test_continuation_pacing_preserves_exact_reply_for_deferred_delivery(monkeypatch):
    from app.services.channels import prompts, whatsapp_pacing
    from app.services.channels.exceptions import ReplyDeferred

    account, org, generation = uuid4(), uuid4(), uuid4()
    bot = SimpleNamespace(
        id=account, organization_id=org, authorization_generation=generation, api_base_url=None
    )
    run = SimpleNamespace(
        id=uuid4(), conversation_id=uuid4(), runs_as_agent=False, status="completed"
    )
    segment = SimpleNamespace(
        tool_calls=[],
        generated_files=[],
        output="synthetic answer",
        run=run,
        outbound=[],
        channel_destination=SimpleNamespace(message_id="in-1"),
    )
    adapter = SimpleNamespace(
        send_message=AsyncMock(
            side_effect=client_module.WhatsAppPersonalBridgeError("send_rate_limited")
        )
    )
    defer = AsyncMock(return_value=True)
    monkeypatch.setattr(prompts, "drawn_picture", AsyncMock(return_value=None))
    monkeypatch.setattr(prompts, "with_preview_links", AsyncMock(return_value="synthetic answer"))
    monkeypatch.setattr(prompts, "get_adapter", lambda _: adapter)
    monkeypatch.setattr(prompts, "unseal_bot_token", lambda _: "synthetic")
    monkeypatch.setattr(whatsapp_pacing, "defer_reply", defer)
    with pytest.raises(ReplyDeferred):
        await prompts.ChannelPrompts(AsyncMock())._send_segment(
            bot, "whatsapp_personal", "1@s.whatsapp.net", segment
        )
    defer.assert_awaited_once_with(
        organization_id=org,
        bot_id=account,
        generation=generation,
        chat_id="1@s.whatsapp.net",
        reply_to="in-1",
        text="synthetic answer",
    )
