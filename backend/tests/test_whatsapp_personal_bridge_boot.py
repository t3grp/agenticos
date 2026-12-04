"""Synthetic boot handshake binds private stop commands to one bridge process."""

from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.clients import whatsapp_personal_bridge as bridge

pytestmark = [pytest.mark.anyio, pytest.mark.security]


async def test_stop_attaches_current_boot_and_preserves_pending(monkeypatch):
    boot, account, generation = uuid4(), uuid4(), uuid4()
    requests = []

    def reply(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"boot_id": str(boot)})
        return httpx.Response(202, json={"state": "pending"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(bridge.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    monkeypatch.setattr(bridge.settings, "WHATSAPP_BRIDGE_SHARED_SECRET", SecretStr("x" * 32))
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_URL", "https://127.0.0.1")
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_PRIVATE_HOSTS", {"127.0.0.1"})
    assert not await bridge.WhatsAppPersonalBridgeClient().stop(account, generation, None)
    import json

    assert [r.method for r in requests] == ["GET", "POST"]
    body = json.loads(requests[1].content)
    assert body == {"generation": str(generation), "logout": True, "boot_id": str(boot)}
    assert str(account) in requests[1].url.path


async def test_unbound_logged_out_response_does_not_confirm_cleanup(monkeypatch):
    boot = uuid4()

    def reply(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"boot_id": str(boot)})
        return httpx.Response(200, json={"state": "logged_out"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(bridge.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    monkeypatch.setattr(bridge.settings, "WHATSAPP_BRIDGE_SHARED_SECRET", SecretStr("x" * 32))
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_URL", "https://127.0.0.1")
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_PRIVATE_HOSTS", {"127.0.0.1"})
    assert not await bridge.WhatsAppPersonalBridgeClient().stop(uuid4(), uuid4(), None)
