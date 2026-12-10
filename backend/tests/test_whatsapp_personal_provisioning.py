"""Owner-bound personal channel provisioning requires live authority and explicit consent."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.core.exceptions import AuthorizationError, BadRequestError
from app.core.permissions import AuthContext, Perm
from app.services import whatsapp_personal_provisioning as provisioning

pytestmark = [pytest.mark.anyio, pytest.mark.security]


@pytest.fixture
def setup_provisioning(monkeypatch):
    db = AsyncMock()
    ctx = AuthContext(user_id=uuid4(), organization_id=uuid4(), role="member")
    account = SimpleNamespace(id=uuid4())
    agent = SimpleNamespace(id=uuid4())
    eligible = AsyncMock(return_value=True)
    create = AsyncMock(return_value=account)
    expose = AsyncMock()
    get_agent = AsyncMock(return_value=agent)
    monkeypatch.setattr(provisioning.provisioning_repo, "eligible_owner", eligible)
    monkeypatch.setattr(provisioning.provisioning_repo, "existing", AsyncMock(return_value=None))
    monkeypatch.setattr(provisioning.provisioning_repo, "create_pair", create)
    monkeypatch.setattr(provisioning.agent_exposure_repo, "create", expose)
    monkeypatch.setattr(provisioning.AgentRegistryService, "get", get_agent)
    monkeypatch.setattr(provisioning, "require_organization_agent", AsyncMock())
    monkeypatch.setattr(provisioning, "refuse_system_agent", lambda *a, **k: None)
    monkeypatch.setattr(provisioning, "record_audit", AsyncMock())
    monkeypatch.setattr(
        provisioning,
        "seal_bot_token",
        lambda *a, **k: SimpleNamespace(ciphertext="sealed", key_version=1),
    )
    return (
        provisioning.WhatsAppPersonalProvisioningService(db),
        ctx,
        account,
        agent,
        eligible,
        create,
        expose,
        get_agent,
    )


async def test_provisioning_binds_authenticated_owner_and_tenant(setup_provisioning):
    service, ctx, account, agent, eligible, create, expose, get_agent = setup_provisioning
    result = await service.provision(
        ctx, agent_id=agent.id, consent_version=provisioning.CONSENT_VERSION, consent_accepted=True
    )
    assert result is account
    assert eligible.await_args.kwargs == {
        "organization_id": ctx.organization_id,
        "user_id": ctx.user_id,
    }
    assert create.await_args.kwargs["organization_id"] == ctx.organization_id
    assert create.await_args.kwargs["user_id"] == ctx.user_id
    assert expose.await_args.kwargs["channel_bot_id"] == account.id
    assert expose.await_args.kwargs["created_by_user_id"] == ctx.user_id
    assert get_agent.await_args.kwargs["perm"] == Perm.AGENTS_PUBLISH


@pytest.mark.parametrize(
    "case",
    [
        "org_disabled",
        "anonymous",
        "publisher_fallback",
        "channel_subject",
        "no_consent",
        "old_consent",
    ],
)
async def test_provisioning_refuses_before_creating_records(setup_provisioning, case):
    service, ctx, _, agent, eligible, create, expose, _ = setup_provisioning
    accepted, version = True, provisioning.CONSENT_VERSION
    if case == "org_disabled":
        eligible.return_value = False
    elif case == "anonymous":
        ctx = replace(ctx, user_id=None)
    elif case == "publisher_fallback":
        ctx = replace(ctx, subject_is_publisher_fallback=True)
    elif case == "channel_subject":
        ctx = replace(ctx, channel_identity_id=uuid4())
    elif case == "no_consent":
        accepted = False
    else:
        version = "old-version"
    with pytest.raises((AuthorizationError, BadRequestError)):
        await service.provision(
            ctx, agent_id=agent.id, consent_version=version, consent_accepted=accepted
        )
    create.assert_not_awaited()
    expose.assert_not_awaited()


async def test_provisioning_seals_exact_nonsecret_routing_claims(setup_provisioning, monkeypatch):
    import json

    service, ctx, _, agent, _, create, _, _ = setup_provisioning
    markers = []

    def seal(token, *, organization_id):
        markers.append((json.loads(token), organization_id))
        return SimpleNamespace(ciphertext="sealed", key_version=1)

    monkeypatch.setattr(provisioning, "seal_bot_token", seal)
    await service.provision(
        ctx, agent_id=agent.id, consent_version=provisioning.CONSENT_VERSION, consent_accepted=True
    )
    claims, sealed_org = markers[0]
    assert sealed_org == ctx.organization_id
    assert claims == {
        "version": 1,
        "account_id": str(create.await_args.kwargs["account_id"]),
        "generation": str(create.await_args.kwargs["generation"]),
        "organization_id": str(ctx.organization_id),
        "owner_user_id": str(ctx.user_id),
    }
