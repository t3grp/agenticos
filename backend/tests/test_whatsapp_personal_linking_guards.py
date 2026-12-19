"""Consent linking has a human-only boundary and fail-closed bridge starts."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import Response

from app.api.routes.v1 import me_whatsapp_personal
from app.clients import whatsapp_personal_bridge as bridge
from app.core.exceptions import (
    AuthorizationError,
    BadRequestError,
    ConfigurationError,
    ConflictError,
)
from app.core.permissions import AuthContext
from app.repositories import whatsapp_personal_cleanup as cleanup_repo
from app.schemas.whatsapp_personal import WhatsAppPersonalQr, WhatsAppPersonalWarnings
from app.services import whatsapp_personal_linking as linking
from app.services.whatsapp_personal_linking import _human_session

pytestmark = [pytest.mark.anyio, pytest.mark.security]


@pytest.mark.parametrize(
    "changes",
    [
        {"api_key_id": uuid4()},
        {"key_internal": True},
        {"is_impersonated": True},
        {"fired_as_creator": "schedule"},
        {"source_run_id": uuid4()},
        {"source_conversation_id": uuid4()},
        {"channel_identity_id": uuid4()},
        {"subject_is_publisher_fallback": True},
        {"routine_id": uuid4()},
        {"is_workflow": True},
    ],
)
def test_linking_requires_a_signed_in_human_session(changes):
    ctx = AuthContext(user_id=uuid4(), organization_id=uuid4(), role="member")
    with pytest.raises(AuthorizationError):
        _human_session(replace(ctx, **changes))


async def test_delayed_start_after_worker_and_bridge_restart_stays_fail_closed(monkeypatch):
    """A resumed pre-crash worker cannot start after revocation or restart.

    The bridge currently lacks durable generation revocation, so an operator
    setting the existing deployment flag cannot bypass this source-level gate.
    """
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    monkeypatch.setattr(bridge, "_DURABLE_START_FENCING_IMPLEMENTED", False)
    client = bridge.WhatsAppPersonalBridgeClient()
    with pytest.raises(bridge.WhatsAppPersonalBridgeError) as error:
        await client.start(uuid4(), uuid4())
    assert error.value.code == "bridge_unavailable"


def test_start_availability_stays_false_until_bridge_fencing_is_implemented():
    assert bridge.available_for_start() is False


def test_bridge_stop_rejects_dns_names_even_when_allowlisted(monkeypatch):
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    monkeypatch.setattr(
        type(bridge.settings), "whatsapp_bridge_secret", lambda self, direction: "s" * 32
    )
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_URL", "https://bridge.internal")
    monkeypatch.setattr(
        bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_PRIVATE_HOSTS", {"bridge.internal"}
    )
    with pytest.raises(bridge.WhatsAppPersonalBridgeError):
        bridge._origin(starting=False)


async def test_bridge_stop_refuses_before_network_when_disabled(monkeypatch):
    monkeypatch.setattr(bridge.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", False)
    client = bridge.WhatsAppPersonalBridgeClient()
    with pytest.raises(bridge.WhatsAppPersonalBridgeError):
        await client.stop(uuid4(), uuid4(), {}, uuid4(), 1)


async def test_manual_removal_does_not_confirm_unlink_without_socket_closure(monkeypatch):
    from contextlib import asynccontextmanager

    ctx = AuthContext(user_id=uuid4(), organization_id=uuid4(), role="owner")
    cleanup = SimpleNamespace(
        status="pending", auth_state_encrypted="synthetic", account_id=uuid4(), generation=uuid4()
    )
    db = AsyncMock()

    @asynccontextmanager
    async def worker_db():
        yield db

    service = linking.WhatsAppPersonalLinkingService(db)
    monkeypatch.setattr(linking, "_worker_db_context", worker_db)
    monkeypatch.setattr(
        linking.owner_repo, "lock", AsyncMock(return_value=SimpleNamespace(boot_id=None))
    )
    monkeypatch.setattr(cleanup_repo, "owner_account", AsyncMock(return_value=None))
    monkeypatch.setattr(cleanup_repo, "owner_cleanup", AsyncMock(return_value=cleanup))
    with pytest.raises(ConflictError, match="awaiting local socket closure"):
        await service.erase_locally(ctx, confirmed=True)
    assert cleanup.status == "pending"
    assert cleanup.auth_state_encrypted == "synthetic"


async def test_status_reads_without_owner_or_account_locks(monkeypatch):
    ctx = AuthContext(user_id=uuid4(), organization_id=uuid4(), role="member")
    owner_access = AsyncMock(return_value=(True, False))
    account = AsyncMock(return_value=None)
    monkeypatch.setattr(cleanup_repo, "owner_access", owner_access)
    monkeypatch.setattr(cleanup_repo, "owner_account", account)
    monkeypatch.setattr(cleanup_repo, "owner_cleanup", AsyncMock(return_value=None))
    await linking.WhatsAppPersonalLinkingService(AsyncMock()).status(ctx)
    assert owner_access.await_args.kwargs["for_update"] is False
    assert not account.await_args.kwargs.get("for_update", False)


async def test_owner_access_lock_skips_the_nullable_custom_role_join():
    """The membership eager-joins its custom role; PostgreSQL cannot lock that side."""
    from unittest.mock import MagicMock

    from sqlalchemy.dialects import postgresql

    result = MagicMock()
    result.tuples.return_value.all.return_value = []
    db = MagicMock(execute=AsyncMock(return_value=result))
    assert await cleanup_repo.owner_access(
        db, organization_id=uuid4(), user_id=uuid4(), for_update=True
    ) == (False, False)
    sql = str(db.execute.await_args.args[0].compile(dialect=postgresql.dialect()))
    assert "LEFT OUTER JOIN custom_roles" in sql
    assert sql.endswith("FOR UPDATE OF organizations, organization_members, users")


async def test_personal_start_requires_opt_in_and_explicit_warnings(monkeypatch):
    ctx = AuthContext(user_id=uuid4(), organization_id=uuid4(), role="owner")
    service = linking.WhatsAppPersonalLinkingService(AsyncMock())
    service._owner = AsyncMock(return_value=(ctx.user_id, False))
    warnings = WhatsAppPersonalWarnings(
        terms_and_number_ban_risk=True,
        full_server_device_access=True,
        unofficial_protocol_breakage=True,
    )
    with pytest.raises(ConflictError):
        await service.start(
            ctx,
            agent_id=uuid4(),
            consent_version=linking.CONSENT_VERSION,
            warnings=warnings,
        )

    service._owner.return_value = (ctx.user_id, True)
    with pytest.raises(BadRequestError):
        await service.start(
            ctx,
            agent_id=uuid4(),
            consent_version=linking.CONSENT_VERSION,
            warnings=WhatsAppPersonalWarnings(
                terms_and_number_ban_risk=True,
                full_server_device_access=False,
                unofficial_protocol_breakage=True,
            ),
        )

    monkeypatch.setattr(linking, "available_for_start", lambda: False)
    with pytest.raises(ConfigurationError):
        await service.start(
            ctx,
            agent_id=uuid4(),
            consent_version=linking.CONSENT_VERSION,
            warnings=warnings,
        )


async def test_qr_route_disables_caching(monkeypatch):
    expires_at = datetime.now(UTC) + timedelta(seconds=30)
    fake_service = SimpleNamespace(
        qr=AsyncMock(return_value=WhatsAppPersonalQr(qr_code="opaque-qr", expires_at=expires_at))
    )
    monkeypatch.setattr(
        me_whatsapp_personal,
        "WhatsAppPersonalLinkingService",
        lambda _db: fake_service,
    )
    response = Response()
    result = await me_whatsapp_personal.read_qr(
        response,
        AsyncMock(),
        AuthContext(user_id=uuid4(), organization_id=uuid4(), role="owner"),
    )
    assert result.qr_code == "opaque-qr"
    assert response.headers["Cache-Control"] == "no-store"


async def test_qr_is_consumed_under_account_lock(monkeypatch):
    ctx = AuthContext(user_id=uuid4(), organization_id=uuid4(), role="owner")
    expires_at = datetime.now(UTC) + timedelta(seconds=30)
    account = SimpleNamespace(
        state="pairing",
        pairing_qr_encrypted="synthetic",
        pairing_qr_expires_at=expires_at,
        secret_key_version=1,
        pairing_qr_guard_ready=True,
        pairing_qr_digest="digest",
    )
    service = linking.WhatsAppPersonalLinkingService(AsyncMock())
    service._owner = AsyncMock(return_value=(ctx.user_id, True))
    lookup = AsyncMock(return_value=account)
    monkeypatch.setattr(linking.cleanup_repo, "owner_account", lookup)
    monkeypatch.setattr(linking, "available_for_start", lambda: True)
    monkeypatch.setattr(linking, "_account_scope", lambda _: "synthetic")
    monkeypatch.setattr(linking, "unseal", lambda *args, **kwargs: "opaque-qr")

    result = await service.qr(ctx)
    assert result.qr_code == "opaque-qr"
    assert result.expires_at == expires_at
    assert account.pairing_qr_encrypted is None
    assert account.pairing_qr_expires_at is None
    service._owner.assert_awaited_with(ctx, lock=True)
    assert lookup.await_args.kwargs["for_update"] is True
    with pytest.raises(ConflictError):
        await service.qr(ctx)


async def test_sweep_filters_disconnected_accounts_before_limit():
    db = AsyncMock()
    result = SimpleNamespace(scalars=lambda: SimpleNamespace(all=list))
    db.execute.return_value = result
    await cleanup_repo.accounts_for_sweep(db, disabled_orgs_only=False, limit=3)
    query = str(db.execute.await_args.args[0])
    assert "NOT (EXISTS" in query
    assert "LIMIT" in query
