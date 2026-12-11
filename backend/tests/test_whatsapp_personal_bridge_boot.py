"""Synthetic boot handshake binds private stop commands to one bridge process."""

import ssl
from uuid import uuid4

import httpx
import pytest

from app.clients import whatsapp_personal_bridge as bridge

pytestmark = [pytest.mark.anyio, pytest.mark.security]


@pytest.fixture(autouse=True)
def synthetic_tls_context(monkeypatch):
    # MockTransport does not use a socket; real mTLS requires a separate integration proof.
    monkeypatch.setattr(bridge, "_tls_context", ssl.create_default_context)


@pytest.fixture(autouse=True)
def staging_gate_enabled(monkeypatch):
    # The bridge client refuses to originate unless the staging pilot gate
    # passes; these synthetic protocol tests run behind that gate, not
    # around it. The gate itself is covered by the config tests.
    monkeypatch.setattr(bridge.settings, "WHATSAPP_STAGING_ENABLED", True)
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_STAGING_ACTIVATION", True)
    monkeypatch.setattr(bridge.settings, "FRONTEND_URL", "https://agenticos.t3.group")
    monkeypatch.setattr(bridge.settings, "PUBLIC_BASE_URL", "https://agenticos-api.t3.group")


async def test_stop_attaches_current_boot_and_preserves_pending(monkeypatch):
    boot, account, generation, operation = uuid4(), uuid4(), uuid4(), uuid4()
    requests = []

    def reply(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"boot_id": str(boot)})
        return httpx.Response(202, json={"state": "pending"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(bridge.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    monkeypatch.setattr(
        type(bridge.settings), "whatsapp_bridge_secret", lambda self, direction: "x" * 32
    )
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_URL", "https://127.0.0.1")
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_PRIVATE_HOSTS", {"127.0.0.1"})
    assert not await bridge.WhatsAppPersonalBridgeClient().stop(
        account, generation, None, operation, 1
    )
    import json

    assert [r.method for r in requests] == ["GET", "POST"]
    body = json.loads(requests[1].content)
    assert body == {
        "generation": str(generation),
        "logout": True,
        "boot_id": str(boot),
        "operation_id": str(operation),
        "owner_epoch": 1,
    }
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
    monkeypatch.setattr(
        type(bridge.settings), "whatsapp_bridge_secret", lambda self, direction: "x" * 32
    )
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_URL", "https://127.0.0.1")
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_PRIVATE_HOSTS", {"127.0.0.1"})
    assert not await bridge.WhatsAppPersonalBridgeClient().stop(uuid4(), uuid4(), None, uuid4(), 1)


@pytest.mark.parametrize(
    "bad_field", [None, "account_id", "generation", "boot_id", "revocation", "closure"]
)
async def test_local_proof_requires_exact_binding(monkeypatch, bad_field):
    boot, account, generation = uuid4(), uuid4(), uuid4()
    proof = {
        "account_id": str(account),
        "generation": str(generation),
        "boot_id": str(boot),
        "revocation": "fsynced",
        "closure": "tracked_closed",
    }
    if bad_field:
        proof[bad_field] = "unknown"

    def reply(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"boot_id": str(boot)})
        return httpx.Response(200, json=proof)

    new_client = httpx.AsyncClient
    client = new_client(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(bridge.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    monkeypatch.setattr(
        type(bridge.settings), "whatsapp_bridge_secret", lambda self, direction: "x" * 32
    )
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_URL", "https://127.0.0.1")
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_PRIVATE_HOSTS", {"127.0.0.1"})
    # Only the synthetic test asserts a verified ownership boundary.
    monkeypatch.setattr(bridge, "_LOCAL_ERASURE_BOUNDARY_VERIFIED", True)
    result = await bridge.WhatsAppPersonalBridgeClient().local_revocation_closed(
        account, generation, uuid4(), 1
    )
    assert result is (bad_field is None)
    if bad_field is None:
        monkeypatch.setattr(bridge, "_LOCAL_ERASURE_BOUNDARY_VERIFIED", False)
        client = new_client(transport=httpx.MockTransport(reply))
        monkeypatch.setattr(bridge.httpx, "AsyncClient", lambda **kwargs: client)
        assert not await bridge.WhatsAppPersonalBridgeClient().local_revocation_closed(
            account, generation, uuid4(), 1
        )


async def test_start_attaches_current_boot_and_refuses_a_stale_response(monkeypatch):
    import json

    boot, account, generation = uuid4(), uuid4(), uuid4()
    requests = []

    def reply(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"boot_id": str(boot)})
        return httpx.Response(409, json={"error": "stale_boot"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(bridge.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(bridge, "_DURABLE_START_FENCING_IMPLEMENTED", True)
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    monkeypatch.setattr(
        type(bridge.settings), "whatsapp_bridge_secret", lambda self, direction: "x" * 32
    )
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_URL", "https://127.0.0.1")
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_PRIVATE_HOSTS", {"127.0.0.1"})
    with pytest.raises(bridge.WhatsAppPersonalBridgeError):
        await bridge.WhatsAppPersonalBridgeClient().start(account, generation)
    assert [r.method for r in requests] == ["GET", "POST"]
    assert json.loads(requests[1].content) == {
        "generation": str(generation),
        "allowed_chats": [],
        "boot_id": str(boot),
    }


@pytest.mark.parametrize("raw_boot", [123, [], {}, None])
@pytest.mark.parametrize("method", ["start", "stop", "local_revocation_closed"])
async def test_malformed_boot_never_escapes_safe_failure(monkeypatch, raw_boot, method):
    def reply(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"boot_id": raw_boot})

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(bridge.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(bridge, "_DURABLE_START_FENCING_IMPLEMENTED", True)
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    monkeypatch.setattr(
        type(bridge.settings), "whatsapp_bridge_secret", lambda self, direction: "x" * 32
    )
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_URL", "https://127.0.0.1")
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_PRIVATE_HOSTS", {"127.0.0.1"})
    service = bridge.WhatsAppPersonalBridgeClient()
    if method == "local_revocation_closed":
        assert not await service.local_revocation_closed(uuid4(), uuid4(), uuid4(), 1)
    elif method == "stop":
        with pytest.raises(bridge.WhatsAppPersonalBridgeError):
            await service.stop(uuid4(), uuid4(), None, uuid4(), 1)
    else:
        with pytest.raises(bridge.WhatsAppPersonalBridgeError):
            await service.start(uuid4(), uuid4())
