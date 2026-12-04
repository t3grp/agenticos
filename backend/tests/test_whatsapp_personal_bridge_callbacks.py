"""The internal bridge must authenticate before accessing owner-bound state."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import AsyncClient
from pydantic import SecretStr

from app.core.config import settings
from app.core.exceptions import AuthorizationError
from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount
from app.services import whatsapp_personal_bridge as bridge

pytestmark = [pytest.mark.anyio, pytest.mark.security]
ROOT = "/api/v1/channels/whatsapp-personal/bridge"
SECRET = "synthetic-test-secret-0123456789abcdef"
HEADERS = {"authorization": f"Bearer {SECRET}"}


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
    )


def _ids(account: WhatsAppPersonalAccount) -> dict[str, str]:
    return {"account_id": str(account.id), "generation": str(account.authorization_generation)}


async def test_authentication_fails_closed_before_service_access(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    account: WhatsAppPersonalAccount,
) -> None:
    monkeypatch.setattr(settings, "WHATSAPP_BRIDGE_SHARED_SECRET", SecretStr(SECRET))
    get = AsyncMock(side_effect=AssertionError("unauthenticated request reached database"))
    monkeypatch.setattr(bridge.bridge_repo, "get_admitted", get)
    for auth in (None, "Bearer wrong", "Basic " + SECRET):
        response = await client.post(
            f"{ROOT}/auth-state",
            json={**_ids(account), "auth_state": {"token": "synthetic"}},
            headers={"authorization": auth} if auth else {},
        )
        assert response.status_code == 401
        assert "synthetic" not in response.text
    get.assert_not_awaited()
    monkeypatch.setattr(settings, "WHATSAPP_BRIDGE_SHARED_SECRET", SecretStr(""))
    assert (await client.get(f"{ROOT}/sessions", headers=HEADERS)).status_code == 401


@pytest.mark.parametrize("endpoint", ["auth-state", "status", "message"])
async def test_revoked_account_or_stale_generation_cannot_write_or_dispatch(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    account: WhatsAppPersonalAccount,
    endpoint: str,
) -> None:
    monkeypatch.setattr(settings, "WHATSAPP_BRIDGE_SHARED_SECRET", SecretStr(SECRET))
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


async def test_message_is_refused_even_for_admitted_account(
    monkeypatch: pytest.MonkeyPatch,
    account: WhatsAppPersonalAccount,
) -> None:
    db = AsyncMock()
    monkeypatch.setattr(bridge.bridge_repo, "get_admitted", AsyncMock(return_value=account))
    with pytest.raises(AuthorizationError):
        await bridge.WhatsAppPersonalBridgeService(db).admit_message(
            account.id, account.authorization_generation
        )
    db.flush.assert_not_awaited()
