"""The internal bridge must authenticate before accessing owner-bound state."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient, Auth

from app.core.config import settings
from app.core.exceptions import AuthorizationError
from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount
from app.services import whatsapp_personal_bridge as bridge

pytestmark = [pytest.mark.anyio, pytest.mark.security]
ROOT = "/api/v1/channels/whatsapp-personal/bridge"
SECRET = "synthetic-test-secret-0123456789abcdef"
HEADERS = {"x-synthetic-sign-request": "1"}


@pytest.fixture
async def client(mock_db_session, monkeypatch):
    """Private route unit fixture; PostgreSQL reservation is covered separately."""
    import json

    from app.api.routes.v1 import _whatsapp_personal_bridge_transport as transport
    from app.clients.whatsapp_personal_bridge import WhatsAppPersonalBridgeClient
    from app.db.session import get_db_session
    from app.services import whatsapp_bridge_control as control_service
    from app.services import whatsapp_bridge_owner as owner_service
    from app.services.whatsapp_bridge_receipt import get_receipt_session_factory
    from app.whatsapp_private import app

    owner = SimpleNamespace(boot_id=uuid4())
    monkeypatch.setattr(transport, "_BOOT_REGISTRY_FENCING_READY", True)
    monkeypatch.setattr(owner_service.whatsapp_bridge_owner, "lock", AsyncMock(return_value=owner))
    # Unit routes stub receipt persistence; never enter a real database factory.
    monkeypatch.setattr(owner_service, "reserve_receipt", AsyncMock(return_value=True))
    monkeypatch.setattr(control_service, "reserve_receipt", AsyncMock(return_value=True))

    def forbidden_receipt_factory():
        raise AssertionError("unit fixture must not open a receipt database")

    monkeypatch.setitem(
        app.dependency_overrides, get_receipt_session_factory, lambda: forbidden_receipt_factory
    )
    monkeypatch.setitem(app.dependency_overrides, get_db_session, lambda: mock_db_session)

    # httpx's ASGITransport never runs the lifespan, so the target preflight
    # the private app runs at startup never executes here. Run the same
    # guard and set the same flag the lifespan sets, so the middleware
    # under test sees the deployment it is written for.
    from app.whatsapp_bridge_target_guard import require_matching_bridge_targets

    migration_url = settings.POSTGRES_MIGRATION_URL
    require_matching_bridge_targets(
        settings.DATABASE_URL_SYNC,
        migration_url.get_secret_value()
        if migration_url is not None
        else settings.DATABASE_URL_SYNC,
    )
    monkeypatch.setattr(app.state, "target_preflight_passed", True, raising=False)

    class SyntheticSigner(Auth):
        def auth_flow(self, request):
            if request.headers.pop("x-synthetic-sign-request", None) == "1":
                payload = json.loads(request.content) if request.content else {}
                boot = UUID(payload["boot_id"]) if "boot_id" in payload else owner.boot_id
                owner.boot_id = boot
                account_id = UUID(payload["account_id"]) if "account_id" in payload else UUID(int=0)
                generation = UUID(payload["generation"]) if "generation" in payload else UUID(int=0)
                request.headers.update(
                    WhatsAppPersonalBridgeClient._headers(
                        request.method,
                        request.url.path,
                        request.content,
                        boot,
                        account_id,
                        generation,
                    )
                )
            yield request

    async with AsyncClient(
        transport=ASGITransport(app=app, client=("127.0.0.1", 12345)),
        base_url="http://test",
        auth=SyntheticSigner(),
    ) as instance:
        yield instance


async def test_sessions_stay_disabled_when_deployment_flag_is_enabled(monkeypatch):
    monkeypatch.setattr(settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    admitted = AsyncMock(side_effect=AssertionError("disabled restore queried accounts"))
    monkeypatch.setattr(bridge.bridge_repo, "list_admitted", admitted)
    assert await bridge.WhatsAppPersonalBridgeService(AsyncMock()).sessions() == []
    admitted.assert_not_awaited()


@pytest.fixture(autouse=True)
def bridge_enabled_for_synthetic_callbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    # The intake gate refuses callbacks unless the staging pilot gate
    # passes; these synthetic callback tests run behind that gate, not
    # around it. The gate itself is covered by the config tests.
    monkeypatch.setattr(settings, "WHATSAPP_STAGING_ENABLED", True)
    monkeypatch.setattr(settings, "WHATSAPP_PERSONAL_STAGING_ACTIVATION", True)
    monkeypatch.setattr(settings, "FRONTEND_URL", "https://agenticos.t3.group")
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", "https://agenticos-api.t3.group")


def test_bridge_intake_defaults_off():
    assert type(settings).model_fields["WHATSAPP_PERSONAL_BRIDGE_ENABLED"].default is False


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "sessions"),
        ("POST", "auth-state"),
        ("POST", "status"),
        ("POST", "message"),
    ],
)
async def test_intake_gate_and_signature_are_both_required(client, monkeypatch, method, path):
    monkeypatch.setattr(type(settings), "whatsapp_bridge_secret", lambda self, direction: SECRET)
    monkeypatch.setattr(settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", False)
    response = await client.request(
        method, f"{ROOT}/{path}", headers=HEADERS, json={} if method == "POST" else None
    )
    assert response.status_code == 401
    monkeypatch.setattr(settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    response = await client.request(
        method,
        f"{ROOT}/{path}",
        headers={"authorization": "Bearer wrong"},
        json={} if method == "POST" else None,
    )
    assert response.status_code == 401


@pytest.fixture
def account() -> WhatsAppPersonalAccount:
    return WhatsAppPersonalAccount(
        id=uuid4(),
        organization_id=uuid4(),
        owner_user_id=uuid4(),
        authorization_generation=uuid4(),
        consent_at=datetime.now(UTC),
        consent_version="synthetic-test-v1",
        secret_key_version=1,
        state="pairing",
        pairing_qr_guard_ready=True,
        pairing_qr_sequence=0,
    )


def _ids(account: WhatsAppPersonalAccount) -> dict[str, str]:
    return {"account_id": str(account.id), "generation": str(account.authorization_generation)}


async def test_authentication_fails_closed_before_service_access(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    account: WhatsAppPersonalAccount,
) -> None:
    monkeypatch.setattr(type(settings), "whatsapp_bridge_secret", lambda self, direction: SECRET)
    get = AsyncMock(side_effect=AssertionError("unauthenticated request reached database"))
    monkeypatch.setattr(bridge.bridge_repo, "get_admitted", get)
    for auth in (None, "Bearer wrong", "Bearer " + SECRET, "Basic " + SECRET):
        response = await client.post(
            f"{ROOT}/auth-state",
            json={**_ids(account), "auth_state": {"token": "synthetic"}},
            headers={"authorization": auth} if auth else {},
        )
        assert response.status_code == 401
        assert "synthetic" not in response.text
    get.assert_not_awaited()
    monkeypatch.setattr(type(settings), "whatsapp_bridge_secret", lambda self, direction: "")
    assert (await client.get(f"{ROOT}/sessions", headers=HEADERS)).status_code == 401


@pytest.mark.parametrize("endpoint", ["auth-state", "status", "message"])
async def test_revoked_account_or_stale_generation_cannot_write_or_dispatch(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    account: WhatsAppPersonalAccount,
    endpoint: str,
) -> None:
    monkeypatch.setattr(type(settings), "whatsapp_bridge_secret", lambda self, direction: SECRET)
    get = AsyncMock(return_value=None)
    monkeypatch.setattr(bridge.bridge_repo, "get_admitted", get)
    payload = {
        "auth-state": {"auth_state": {"secret": "synthetic"}},
        "status": {"state": "authenticated", "self_jid": "123@s.whatsapp.net"},
        "message": {
            "message_id": "m1",
            "chat_id": "123@s.whatsapp.net",
            "sender_id": "123@s.whatsapp.net",
            "is_self_chat": True,
            "from_me": True,
            "text": "synthetic",
        },
    }[endpoint]
    response = await client.post(
        f"{ROOT}/{endpoint}", json={**_ids(account), **payload}, headers=HEADERS
    )
    assert response.status_code == 403
    assert "synthetic" not in response.text
    assert get.await_args.kwargs == {
        "account_id": account.id,
        "generation": account.authorization_generation,
    }
    assert account.auth_state_encrypted is None
    assert account.state == "pairing"


async def test_bridge_state_uses_account_owner_and_organization_vault_scope(
    monkeypatch: pytest.MonkeyPatch,
    account: WhatsAppPersonalAccount,
) -> None:
    db = AsyncMock()
    monkeypatch.setattr(bridge.bridge_repo, "get_admitted", AsyncMock(return_value=account))
    sealed = []

    def seal(value, *, scope, key_version):
        sealed.append((value, scope, key_version))
        return SimpleNamespace(ciphertext="sealed")

    monkeypatch.setattr(bridge, "seal", seal)
    service = bridge.WhatsAppPersonalBridgeService(db)
    await service.auth_state(account.id, account.authorization_generation, {"creds": "synthetic"})
    assert account.auth_state_encrypted == "sealed"
    assert sealed[0][1] == bridge._scope(account)
    assert sealed[0][1] != bridge._scope(
        WhatsAppPersonalAccount(
            id=account.id,
            organization_id=account.organization_id,
            owner_user_id=uuid4(),
        )
    )
    assert sealed[0][2] == 1
    db.flush.assert_awaited_once()


async def test_invalid_payload_never_echoes_credentials(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, account: WhatsAppPersonalAccount
) -> None:
    monkeypatch.setattr(type(settings), "whatsapp_bridge_secret", lambda self, direction: SECRET)
    get = AsyncMock(side_effect=AssertionError("invalid request reached the account"))
    monkeypatch.setattr(bridge.bridge_repo, "get_admitted", get)
    payload = {**_ids(account), "auth_state": "synthetic-private-value"}
    response = await client.post(f"{ROOT}/auth-state", json=payload, headers=HEADERS)
    assert response.status_code == 400
    assert "synthetic-private-value" not in response.text
    get.assert_not_awaited()


async def test_pairing_status_requires_qr_and_seals_it_to_owner(
    monkeypatch: pytest.MonkeyPatch, account: WhatsAppPersonalAccount
) -> None:
    from app.core.exceptions import BadRequestError

    db = AsyncMock()
    monkeypatch.setattr(bridge.bridge_repo, "get_admitted", AsyncMock(return_value=account))
    seal = Mock(return_value=SimpleNamespace(ciphertext="sealed-qr"))
    monkeypatch.setattr(bridge, "seal", seal)
    service = bridge.WhatsAppPersonalBridgeService(db)
    with pytest.raises(BadRequestError):
        await service.status(account.id, account.authorization_generation, "pairing")
    seal.assert_not_called()
    expiry = int((datetime.now(UTC) + timedelta(seconds=15)).timestamp())
    await service.status(
        account.id,
        account.authorization_generation,
        "pairing",
        qr="synthetic-qr",
        qr_seq=1,
        qr_expires_at=expiry,
    )
    assert account.pairing_qr_encrypted == "sealed-qr"
    assert account.pairing_qr_expires_at is not None
    assert seal.call_args.kwargs["scope"] == bridge._scope(account)

    # A retry cannot reissue a consumed QR; a new sequence can rotate it.
    account.pairing_qr_encrypted = None
    account.pairing_qr_expires_at = None
    await service.status(
        account.id,
        account.authorization_generation,
        "pairing",
        qr="synthetic-qr",
        qr_seq=1,
        qr_expires_at=expiry,
    )
    assert account.pairing_qr_encrypted is None
    await service.status(
        account.id,
        account.authorization_generation,
        "pairing",
        qr="other-qr",
        qr_seq=2,
        qr_expires_at=expiry,
    )
    assert account.pairing_qr_encrypted == "sealed-qr"


async def test_sessions_require_auth_and_are_not_cacheable(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(type(settings), "whatsapp_bridge_secret", lambda self, direction: SECRET)
    listed = AsyncMock(return_value=[])
    monkeypatch.setattr(bridge.bridge_repo, "list_admitted", listed)
    assert (await client.get(f"{ROOT}/sessions")).status_code == 401
    listed.assert_not_awaited()
    response = await client.get(f"{ROOT}/sessions", headers=HEADERS)
    assert response.status_code == 200
    assert response.json() == {"accounts": []}
    assert response.headers["cache-control"] == "no-store"
    listed.assert_not_awaited()


@pytest.fixture
def delivery(monkeypatch: pytest.MonkeyPatch, account: WhatsAppPersonalAccount):
    from app.services.channel_bot import ChannelBotService

    account.state = "authenticated"
    account.self_jid = "111@s.whatsapp.net"
    account.allowed_chats_encrypted = "sealed-allowlist"
    bot = SimpleNamespace(
        id=account.id,
        organization_id=account.organization_id,
        authorization_generation=account.authorization_generation,
        platform="whatsapp_personal",
        is_active=True,
        webhook_mode=True,
        access_policy={},
    )
    monkeypatch.setattr(bridge.bridge_repo, "get_admitted", AsyncMock(return_value=account))
    monkeypatch.setattr(bridge.channel_bot_repo, "get_for_inbound", AsyncMock(return_value=bot))
    monkeypatch.setattr(bridge, "_open", lambda *_: '["222@s.whatsapp.net"]')
    identity = SimpleNamespace(
        user_id=account.owner_user_id,
        is_active=True,
        platform="whatsapp_personal",
        vouched_username=None,
    )
    identity_get = AsyncMock(return_value=identity)
    monkeypatch.setattr(bridge.identity_repo, "get_by_platform_user", identity_get)
    monkeypatch.setattr(bridge.member_repo, "get_active", AsyncMock(return_value=object()))
    queue = AsyncMock()
    monkeypatch.setattr(ChannelBotService, "queue_message", queue)
    return bridge.WhatsAppPersonalBridgeService(AsyncMock()), bot, identity, queue


async def test_admitted_self_chat_is_enqueued_as_owner_scoped_message(account, delivery):
    service, bot, _, queue = delivery
    await service.admit_message(
        account.id,
        account.authorization_generation,
        message_id="synthetic-id",
        chat_id=account.self_jid,
        sender_id=account.self_jid,
        is_self_chat=True,
        from_me=True,
        text="synthetic message",
    )
    queued_bot, incoming = queue.await_args.args
    assert queued_bot is bot
    assert incoming.platform == "whatsapp_personal"
    assert incoming.bot_id == str(account.id)
    assert incoming.platform_chat_id == account.self_jid
    assert incoming.platform_user_id == account.self_jid
    assert incoming.text == "synthetic message"
    assert incoming.message_id == "synthetic-id"


async def test_allowed_contact_requires_separate_active_linked_identity(account, delivery):
    service, _, identity, queue = delivery
    identity.user_id = uuid4()
    await service.admit_message(
        account.id,
        account.authorization_generation,
        message_id="contact-id",
        chat_id="222@s.whatsapp.net",
        sender_id="222@s.whatsapp.net",
        is_self_chat=False,
        from_me=False,
        text="synthetic contact message",
    )
    assert queue.await_count == 1
    assert queue.await_args.args[1].platform_user_id == "222@s.whatsapp.net"


@pytest.mark.parametrize(
    "change",
    [
        "unlisted",
        "group",
        "wrong_sender",
        "spoof_self",
        "outbound_first",
        "wrong_owner",
        "inactive_identity",
        "inactive_bot",
        "cross_tenant_bot",
        "changed_bot_generation",
    ],
)
async def test_message_scope_refuses_before_enqueue(account, delivery, change):
    service, bot, identity, queue = delivery
    payload = {
        "message_id": "synthetic-id",
        "chat_id": account.self_jid,
        "sender_id": account.self_jid,
        "is_self_chat": True,
        "from_me": True,
        "text": "synthetic message",
    }
    if change == "unlisted":
        payload.update(
            chat_id="333@s.whatsapp.net",
            sender_id="333@s.whatsapp.net",
            is_self_chat=False,
            from_me=False,
        )
    elif change == "group":
        payload.update(chat_id="333@g.us", sender_id="333@g.us", is_self_chat=False, from_me=False)
    elif change == "wrong_sender":
        payload["sender_id"] = "333@s.whatsapp.net"
    elif change == "spoof_self":
        payload["is_self_chat"] = False
    elif change == "outbound_first":
        payload["from_me"] = False
    elif change == "wrong_owner":
        identity.user_id = uuid4()
    elif change == "inactive_identity":
        identity.is_active = False
    elif change == "inactive_bot":
        bot.is_active = False
    elif change == "cross_tenant_bot":
        bot.organization_id = uuid4()
    elif change == "changed_bot_generation":
        bot.authorization_generation = uuid4()
    with pytest.raises(AuthorizationError):
        await service.admit_message(account.id, account.authorization_generation, **payload)
    queue.assert_not_awaited()


async def test_revoked_scope_is_rechecked_when_queued_work_runs(account, delivery, monkeypatch):
    service, _, _, queue = delivery
    await service.admit_message(
        account.id,
        account.authorization_generation,
        message_id="synthetic-id",
        chat_id=account.self_jid,
        sender_id=account.self_jid,
        is_self_chat=True,
        from_me=True,
        text="synthetic message",
    )
    queue.assert_awaited_once()
    monkeypatch.setattr(bridge.bridge_repo, "get_admitted", AsyncMock(return_value=None))
    with pytest.raises(AuthorizationError):
        await service.authorize_queued(
            account.id, account.authorization_generation, account.self_jid, account.self_jid
        )


async def test_authenticated_message_callback_queues_only_after_authentication(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, account, delivery
):
    monkeypatch.setattr(type(settings), "whatsapp_bridge_secret", lambda self, direction: SECRET)
    _, _, _, queue = delivery
    payload = {
        **_ids(account),
        "message_id": "synthetic-id",
        "chat_id": account.self_jid,
        "sender_id": account.self_jid,
        "is_self_chat": True,
        "from_me": True,
        "text": "synthetic message",
    }
    assert (await client.post(f"{ROOT}/message", json=payload)).status_code == 401
    queue.assert_not_awaited()
    response = await client.post(f"{ROOT}/message", json=payload, headers=HEADERS)
    assert response.status_code == 204
    assert queue.await_args.args[1].text == "synthetic message"


@pytest.mark.parametrize("text", ["synthetic message", "/stop"])
@pytest.mark.parametrize("revoked", [False, True])
async def test_worker_rechecks_scope_before_routing_message_or_control(
    account, delivery, monkeypatch, text, revoked
):
    from contextlib import asynccontextmanager

    from app.services.channels import sms_prompts
    from app.services.channels.router import ChannelMessageRouter
    from app.worker.jobs import ChannelMessage
    from app.worker.tasks import channel_tasks

    _, bot, _, _ = delivery
    job = ChannelMessage(
        receipt_id=uuid4(),
        organization_id=account.organization_id,
        bot_id=account.id,
        authorization_generation=account.authorization_generation,
        platform="whatsapp_personal",
        platform_user_id=account.self_jid,
        platform_chat_id=account.self_jid,
        chat_type="private",
        text=text,
        message_id="synthetic-id",
    )
    db = AsyncMock()

    @asynccontextmanager
    async def session():
        yield db

    monkeypatch.setattr(channel_tasks, "get_db_context", session)
    monkeypatch.setattr(channel_tasks, "ensure_channel_adapters", lambda: None)
    monkeypatch.setattr(bridge.channel_bot_repo, "get_for_inbound", AsyncMock(return_value=bot))
    if revoked:
        monkeypatch.setattr(bridge.bridge_repo, "get_admitted", AsyncMock(return_value=None))
    monkeypatch.setattr(sms_prompts, "answer", AsyncMock(return_value=None))
    routed = AsyncMock()
    monkeypatch.setattr(ChannelMessageRouter, "route", routed)
    if revoked:
        with pytest.raises(AuthorizationError):
            await channel_tasks.process_channel_message(job)
        routed.assert_not_awaited()
    else:
        await channel_tasks.process_channel_message(job)
        incoming = routed.await_args.args[0]
        assert incoming.bot_id == str(account.id)
        assert incoming.platform_user_id == account.self_jid
        assert incoming.platform_chat_id == account.self_jid
        assert incoming.text == text
        assert routed.await_args.args[1] is db


async def test_callback_worker_creates_separate_owner_conversation(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, account, delivery
):
    """The admitted callback follows the channel path into an owner-bound conversation."""
    from contextlib import asynccontextmanager

    from app.services.channels import observation, sms_prompts
    from app.services.channels import router as channel_router
    from app.services.channels.ingress import normalize
    from app.services.channels.prompts import ChannelPrompts
    from app.services.channels.router import ChannelMessageRouter
    from app.worker.tasks import channel_tasks

    monkeypatch.setattr(type(settings), "whatsapp_bridge_secret", lambda self, direction: SECRET)
    _, bot, identity, queue = delivery
    identity.id = uuid4()
    incoming_body = {
        **_ids(account),
        "message_id": "synthetic-id",
        "chat_id": account.self_jid,
        "sender_id": account.self_jid,
        "is_self_chat": True,
        "from_me": True,
        "text": "synthetic message",
    }
    response = await client.post(f"{ROOT}/message", json=incoming_body, headers=HEADERS)
    assert response.status_code == 204
    incoming = queue.await_args.args[1]
    job = normalize(bot, incoming)
    db = AsyncMock()

    @asynccontextmanager
    async def session():
        yield db

    monkeypatch.setattr(channel_tasks, "get_db_context", session)
    monkeypatch.setattr(channel_tasks, "ensure_channel_adapters", lambda: None)
    monkeypatch.setattr(sms_prompts, "answer", AsyncMock(return_value=None))
    monkeypatch.setattr(observation, "observe", AsyncMock())
    monkeypatch.setattr(ChannelMessageRouter, "resolve_addressing", AsyncMock())
    monkeypatch.setattr(ChannelMessageRouter, "_check_access", lambda *a, **k: None)
    monkeypatch.setattr(ChannelMessageRouter, "_is_overheard", lambda *a: False)
    monkeypatch.setattr(ChannelMessageRouter, "_resolve_identity", AsyncMock(return_value=identity))
    monkeypatch.setattr(ChannelMessageRouter, "_admits_unlinked", lambda *a: False)
    monkeypatch.setattr(ChannelMessageRouter, "_handle_command", AsyncMock(return_value=None))
    monkeypatch.setattr(
        ChannelMessageRouter, "_sender_is_active_member", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(ChannelMessageRouter, "_check_rate_limit", AsyncMock())
    monkeypatch.setattr(ChannelPrompts, "reply", AsyncMock(return_value=True))
    monkeypatch.setattr(
        channel_router.channel_session_repo, "get_by_bot_and_chat", AsyncMock(return_value=None)
    )
    conversation_id = uuid4()
    create_conversation = AsyncMock(return_value=SimpleNamespace(id=conversation_id))
    monkeypatch.setattr(
        channel_router.conversation_repo, "create_conversation", create_conversation
    )
    channel_session = SimpleNamespace(conversation_id=conversation_id)
    create_session = AsyncMock(return_value=channel_session)
    monkeypatch.setattr(channel_router.channel_session_repo, "create", create_session)
    monkeypatch.setattr(
        channel_router.channel_session_repo, "touch", AsyncMock(return_value=channel_session)
    )

    async def route(self, incoming, db):
        await self._route_inner(incoming, db)

    monkeypatch.setattr(ChannelMessageRouter, "route", route)
    await channel_tasks.process_channel_message(job)
    assert create_conversation.await_args.kwargs["user_id"] == account.owner_user_id
    assert create_conversation.await_args.kwargs["organization_id"] == account.organization_id
    assert create_session.await_args.kwargs["conversation_id"] == conversation_id
    assert create_session.await_args.kwargs["platform_chat_id"] == account.self_jid


async def test_self_chat_callback_reaches_router_and_one_stub_model_reply(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, account, delivery
):
    """Use the existing callback, conversation router and a synthetic model answer."""
    import json
    from contextlib import asynccontextmanager

    from app.clients.whatsapp_personal_bridge import WhatsAppPersonalBridgeClient
    from app.db import session as sessions
    from app.services.channels import observation, sms_prompts
    from app.services.channels import router as channel_router
    from app.services.channels.ingress import normalize
    from app.services.channels.mentions import AnsweredTurn, ChannelAgentRouter
    from app.services.channels.prompts import ChannelPrompts
    from app.services.channels.router import ChannelMessageRouter
    from app.services.channels.whatsapp_personal import WhatsAppPersonalAdapter
    from app.worker.tasks import channel_tasks

    monkeypatch.setattr(type(settings), "whatsapp_bridge_secret", lambda self, direction: SECRET)
    _, bot, identity, queue = delivery
    identity.id = uuid4()
    bot.stream_answers = False
    bot.rate_answers = False
    response = await client.post(
        f"{ROOT}/message",
        json={
            **_ids(account),
            "message_id": "in-1",
            "chat_id": account.self_jid,
            "sender_id": account.self_jid,
            "is_self_chat": True,
            "from_me": True,
            "text": "synthetic question",
        },
        headers=HEADERS,
    )
    assert response.status_code == 204
    incoming = queue.await_args.args[1]
    job = normalize(bot, incoming)
    db = AsyncMock()

    @asynccontextmanager
    async def session():
        yield db

    monkeypatch.setattr(channel_tasks, "get_db_context", session)
    monkeypatch.setattr(sessions, "get_worker_db_context", session)
    monkeypatch.setattr(channel_tasks, "ensure_channel_adapters", lambda: None)
    monkeypatch.setattr(sms_prompts, "answer", AsyncMock(return_value=None))
    monkeypatch.setattr(observation, "observe", AsyncMock())
    monkeypatch.setattr(ChannelMessageRouter, "resolve_addressing", AsyncMock())
    monkeypatch.setattr(ChannelMessageRouter, "_check_access", lambda *a, **k: None)
    monkeypatch.setattr(ChannelMessageRouter, "_is_overheard", lambda *a: False)
    monkeypatch.setattr(ChannelMessageRouter, "_resolve_identity", AsyncMock(return_value=identity))
    monkeypatch.setattr(ChannelMessageRouter, "_admits_unlinked", lambda *a: False)
    monkeypatch.setattr(ChannelMessageRouter, "_handle_command", AsyncMock(return_value=None))
    monkeypatch.setattr(
        ChannelMessageRouter, "_sender_is_active_member", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(ChannelMessageRouter, "_check_rate_limit", AsyncMock())
    conversation = SimpleNamespace(conversation_id=uuid4(), turn_count=0)
    monkeypatch.setattr(
        ChannelMessageRouter, "_resolve_session", AsyncMock(return_value=conversation)
    )
    monkeypatch.setattr(ChannelPrompts, "reply", AsyncMock(return_value=False))
    monkeypatch.setattr(ChannelMessageRouter, "_channel_directory", lambda *a: None)
    monkeypatch.setattr(ChannelMessageRouter, "_receive_files", AsyncMock(return_value=([], [])))
    monkeypatch.setattr(ChannelMessageRouter, "_transcribe", AsyncMock(return_value=([], [])))
    monkeypatch.setattr(
        ChannelMessageRouter, "_thread_context", AsyncMock(return_value=([], [], []))
    )
    history = SimpleNamespace(extend_public_context=lambda _: None)
    monkeypatch.setattr(ChannelMessageRouter, "_load_history", AsyncMock(return_value=history))
    monkeypatch.setattr(ChannelMessageRouter, "_answer_mention", AsyncMock(return_value=False))
    monkeypatch.setattr(ChannelMessageRouter, "_start_workflow", AsyncMock(return_value=False))
    monkeypatch.setattr(ChannelMessageRouter, "_acknowledge", AsyncMock())
    monkeypatch.setattr(ChannelMessageRouter, "_open_reply", AsyncMock(return_value=(None, None)))
    model = AsyncMock(return_value=AnsweredTurn(text="synthetic answer"))
    monkeypatch.setattr(ChannelAgentRouter, "answer_default", model)
    token = json.dumps(
        {
            "version": 1,
            "account_id": str(account.id),
            "generation": str(account.authorization_generation),
            "organization_id": str(account.organization_id),
            "owner_user_id": str(account.owner_user_id),
        }
    )
    monkeypatch.setattr(channel_router, "unseal_bot_token", lambda _: token)
    monkeypatch.setattr(channel_router, "get_adapter", lambda _: WhatsAppPersonalAdapter())
    send = AsyncMock(return_value="out-1")
    monkeypatch.setattr(WhatsAppPersonalBridgeClient, "send", send)

    async def route(self, value, session_db):
        await self._route_inner(value, session_db)

    monkeypatch.setattr(ChannelMessageRouter, "route", route)
    await channel_tasks.process_channel_message(job)
    model.assert_awaited_once()
    send.assert_awaited_once_with(
        account.id, account.authorization_generation, account.self_jid, "in-1", "synthetic answer"
    )


async def test_selected_contact_membership_is_rechecked_before_reply(
    account, delivery, monkeypatch
):
    service, _, identity, _ = delivery
    identity.user_id = uuid4()
    member = AsyncMock(return_value=object())
    monkeypatch.setattr(bridge.member_repo, "get_active", member)
    await service.authorize_queued(
        account.id, account.authorization_generation, "222@s.whatsapp.net", "222@s.whatsapp.net"
    )
    member.return_value = None
    with pytest.raises(AuthorizationError):
        await service.authorize_queued(
            account.id, account.authorization_generation, "222@s.whatsapp.net", "222@s.whatsapp.net"
        )


async def test_recovery_admission_is_gated_and_boot_bound(client, account, monkeypatch):
    monkeypatch.setattr(type(settings), "whatsapp_bridge_secret", lambda self, direction: SECRET)
    monkeypatch.setattr(bridge, "available_for_start", lambda: False)
    boot = uuid4()
    admission_id = uuid4()
    body = {**_ids(account), "boot_id": str(boot), "admission_id": str(admission_id)}
    candidate = AsyncMock(return_value=account)
    monkeypatch.setattr(bridge.bridge_repo, "recovery_candidate", candidate)
    # Recovery admission requires an active webhook bot for the account and
    # no outstanding cleanup or unsettled stop for the generation; stub
    # those collaborators the way the delivery fixture does for messages.
    bot = SimpleNamespace(
        id=account.id,
        organization_id=account.organization_id,
        authorization_generation=account.authorization_generation,
        platform="whatsapp_personal",
        is_active=True,
        webhook_mode=True,
    )
    monkeypatch.setattr(bridge.channel_bot_repo, "get_for_inbound", AsyncMock(return_value=bot))
    monkeypatch.setattr(
        bridge.cleanup_repo, "cleanup_for_generation", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        bridge.operation_repo, "has_unsettled_stop", AsyncMock(return_value=False)
    )
    assert (await client.post(f"{ROOT}/recovery-admission", json=body)).status_code == 401
    malformed = await client.post(
        f"{ROOT}/recovery-admission", headers=HEADERS, json={**body, "admission_id": "invalid"}
    )
    assert malformed.status_code == 400
    refused = await client.post(f"{ROOT}/recovery-admission", headers=HEADERS, json=body)
    assert refused.status_code == 403
    candidate.assert_not_awaited()
    monkeypatch.setattr(bridge, "available_for_start", lambda: True)
    account.state = "authenticated"
    account.auth_state_encrypted = "synthetic-sealed"
    monkeypatch.setattr(bridge, "_open", lambda *_: '{"creds":{},"keys":{}}')
    accepted = await client.post(f"{ROOT}/recovery-admission", headers=HEADERS, json=body)
    assert accepted.status_code == 200
    result = accepted.json()
    assert result["account_id"] == str(account.id)
    assert result["generation"] == str(account.authorization_generation)
    assert result["boot_id"] == str(boot)
    assert result["admission_id"] == str(admission_id)
    assert result["owner_user_id"] == str(account.owner_user_id)
    assert result["organization_id"] == str(account.organization_id)
    assert accepted.headers["cache-control"] == "no-store"
    from app.core.exceptions import BadRequestError

    monkeypatch.setattr(
        bridge,
        "_open",
        lambda *_: (_ for _ in ()).throw(BadRequestError(message="synthetic corrupt state")),
    )
    corrupt = await client.post(f"{ROOT}/recovery-admission", headers=HEADERS, json=body)
    assert corrupt.status_code == 403
    assert "synthetic corrupt state" not in corrupt.text
    candidate.return_value = None
    assert (
        await client.post(f"{ROOT}/recovery-admission", headers=HEADERS, json=body)
    ).status_code == 403


async def test_recovery_candidates_are_gated_identifiers_only(client, account, monkeypatch):
    monkeypatch.setattr(type(settings), "whatsapp_bridge_secret", lambda self, direction: SECRET)
    listed = AsyncMock(return_value=[account])
    monkeypatch.setattr(bridge.bridge_repo, "list_recovery_candidates", listed)
    monkeypatch.setattr(bridge, "available_for_start", lambda: False)
    response = await client.get(f"{ROOT}/recovery-candidates", headers=HEADERS)
    assert response.status_code == 200 and response.json() == {"accounts": []}
    listed.assert_not_awaited()
    monkeypatch.setattr(bridge, "available_for_start", lambda: True)
    response = await client.get(f"{ROOT}/recovery-candidates", headers=HEADERS)
    assert response.status_code == 200
    assert response.json() == {"accounts": [_ids(account)]}
    assert response.headers["cache-control"] == "no-store"
