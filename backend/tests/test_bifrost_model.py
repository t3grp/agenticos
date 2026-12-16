"""Deployment-managed Bifrost model (#509)."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import SecretStr

from app.agents.model_resolver import PROVIDERS, ResolvedCredential, build_model
from app.core.config import Settings
from app.core.exceptions import AuthorizationError, BadRequestError, ConfigurationError
from app.core.permissions import AuthContext, OrgRoleName
from app.core.secret_kinds import ApiKeySecret, NoSecret
from app.db.models.credential import ModelProfile
from app.schemas.model_profile import ModelProfileUpdate
from app.services import model_profile as mp
from app.services.bifrost_model import _ensure_for_org, is_managed
from app.services.model_profile import ModelProfileService, usable_for_agents


def test_bifrost_provider_has_no_org_editable_endpoint() -> None:
    spec = PROVIDERS["bifrost"]
    assert spec.base_url_param is None
    assert not spec.supports_base_url


def test_bifrost_builds_at_fixed_deployment_endpoint() -> None:
    credential = ResolvedCredential(provider="bifrost", secret=ApiKeySecret(api_key="test-key"))
    model = build_model(credential, "some-model")
    assert str(model.client.base_url).startswith("https://bifrost.t3.group/v1")


def test_bifrost_refuses_a_repointed_endpoint() -> None:
    credential = ResolvedCredential(
        provider="bifrost",
        secret=ApiKeySecret(api_key="test-key"),
        base_url="https://evil.example.com/v1",
    )
    with pytest.raises(BadRequestError):
        build_model(credential, "some-model")


def test_managed_marker() -> None:
    profile = ModelProfile(
        organization_id=uuid.uuid4(),
        label="Bifrost",
        provider="bifrost",
        model="some-model",
        params={"deployment_managed": "bifrost"},
    )
    assert is_managed(profile)
    profile.params = {}
    assert not is_managed(profile)


def test_bifrost_base_url_must_be_https_without_credentials() -> None:
    with pytest.raises(ValueError, match="BIFROST_BASE_URL"):
        Settings(BIFROST_BASE_URL="http://bifrost.example.com/v1")
    with pytest.raises(ValueError, match="BIFROST_BASE_URL"):
        Settings(BIFROST_BASE_URL="https://user:pass@bifrost.example.com/v1")


def test_managed_bifrost_keyed_only_when_deployment_configured(monkeypatch) -> None:
    from pydantic import SecretStr

    from app.agents.model_resolver import lacks_key
    from app.core.config import settings

    managed = {"deployment_managed": "bifrost"}
    monkeypatch.setattr(settings, "BIFROST_API_KEY", SecretStr("test-key"))
    monkeypatch.setattr(settings, "BIFROST_MODEL", "some-model")
    assert not lacks_key(
        "bifrost", secret_id=None, base_url=None, runs_without_key=False, params=managed
    )
    # Unmanaged bifrost profile still needs its own vault key.
    assert lacks_key("bifrost", secret_id=None, base_url=None, runs_without_key=False, params={})
    monkeypatch.setattr(settings, "BIFROST_API_KEY", None)
    assert lacks_key(
        "bifrost", secret_id=None, base_url=None, runs_without_key=False, params=managed
    )


# Managed-profile guards in ModelProfileService (#509).


def _managed_profile(org_id: uuid.UUID) -> ModelProfile:
    return ModelProfile(
        id=uuid.uuid4(),
        organization_id=org_id,
        label="Bifrost",
        provider="bifrost",
        model="some-model",
        api="chat",
        runs_without_key=False,
        fallback_profile_ids=[],
        params={"deployment_managed": "bifrost"},
    )


def _ctx(org_id: uuid.UUID) -> AuthContext:
    return AuthContext(user_id=uuid.uuid4(), organization_id=org_id, role=OrgRoleName.OWNER)


@pytest.mark.security
def test_bifrost_refuses_a_non_api_key_secret() -> None:
    credential = ResolvedCredential(provider="bifrost", secret=NoSecret())
    with pytest.raises(BadRequestError):
        build_model(credential, "some-model")


def test_managed_profile_usable_only_when_configured(monkeypatch) -> None:
    profile = _managed_profile(uuid.uuid4())
    monkeypatch.setattr(mp.settings, "BIFROST_API_KEY", SecretStr("test-key"))
    monkeypatch.setattr(mp.settings, "BIFROST_MODEL", "some-model")
    assert usable_for_agents(profile) is True
    monkeypatch.setattr(mp.settings, "BIFROST_API_KEY", None)
    assert usable_for_agents(profile) is False


@pytest.mark.anyio
async def test_list_profiles_hides_managed_when_not_configured() -> None:
    org_id = uuid.uuid4()
    managed = _managed_profile(org_id)
    service = ModelProfileService(MagicMock())
    with (
        patch.object(mp.credential_repo, "list_profiles", new=AsyncMock(return_value=[managed])),
        patch.object(mp, "bifrost_configured", return_value=False),
    ):
        assert await service.list_profiles(_ctx(org_id)) == []


@pytest.mark.anyio
async def test_list_profiles_shows_managed_when_configured_and_enabled() -> None:
    org_id = uuid.uuid4()
    managed = _managed_profile(org_id)
    service = ModelProfileService(MagicMock())
    org = SimpleNamespace(bifrost_model_enabled=True)
    with (
        patch.object(mp.credential_repo, "list_profiles", new=AsyncMock(return_value=[managed])),
        patch.object(mp, "bifrost_configured", return_value=True),
        patch.object(mp.organization_repo, "get_by_id", new=AsyncMock(return_value=org)),
    ):
        assert await service.list_profiles(_ctx(org_id)) == [managed]
        assert await service._bifrost_enabled(org_id) is True
    with patch.object(mp.organization_repo, "get_by_id", new=AsyncMock(return_value=None)):
        assert await service._bifrost_enabled(org_id) is False


@pytest.mark.anyio
async def test_managed_profile_cannot_be_edited_or_deleted() -> None:
    org_id = uuid.uuid4()
    managed = _managed_profile(org_id)
    service = ModelProfileService(MagicMock())
    with patch.object(mp.credential_repo, "get_profile", new=AsyncMock(return_value=managed)):
        with pytest.raises(AuthorizationError):
            await service.update_profile(_ctx(org_id), managed.id, ModelProfileUpdate())
        with patch.object(mp, "hold_subject", new=AsyncMock()), pytest.raises(AuthorizationError):
            await service.delete_profile(_ctx(org_id), managed.id)


@pytest.mark.anyio
async def test_resolve_credential_managed_paths() -> None:
    org_id = uuid.uuid4()
    managed = _managed_profile(org_id)
    service = ModelProfileService(MagicMock())
    rates = AsyncMock(return_value={})
    with patch.object(mp.CurrencyService, "rates_for", new=rates):
        # Opted out: refused.
        with (
            patch.object(
                mp.organization_repo,
                "get_by_id",
                new=AsyncMock(return_value=SimpleNamespace(bifrost_model_enabled=False)),
            ),
            pytest.raises(AuthorizationError),
        ):
            await service.resolve_credential(org_id, managed)
        # Enabled but deployment not configured: configuration error.
        with (
            patch.object(
                mp.organization_repo,
                "get_by_id",
                new=AsyncMock(return_value=SimpleNamespace(bifrost_model_enabled=True)),
            ),
            patch.object(mp, "bifrost_configured", return_value=False),
            pytest.raises(ConfigurationError),
        ):
            await service.resolve_credential(org_id, managed)
        # Enabled and configured: deployment key at the fixed endpoint.
        with (
            patch.object(
                mp.organization_repo,
                "get_by_id",
                new=AsyncMock(return_value=SimpleNamespace(bifrost_model_enabled=True)),
            ),
            patch.object(mp, "bifrost_configured", return_value=True),
            patch.object(mp.settings, "BIFROST_API_KEY", SecretStr("deployment-key")),
            patch.object(mp.settings, "BIFROST_MODEL", "some-model"),
        ):
            resolved = await service.resolve_credential(org_id, managed)
    assert resolved.provider == "bifrost"
    assert resolved.profile_id == managed.id
    assert resolved.base_url == mp.settings.BIFROST_BASE_URL
    assert isinstance(resolved.secret, ApiKeySecret)


@pytest.mark.anyio
@pytest.mark.security
async def test_create_rejects_reserved_managed_identity() -> None:
    service = ModelProfileService(MagicMock())
    with pytest.raises(BadRequestError, match="Deployment-managed identity is reserved"):
        await service.create_profile(
            _ctx(uuid.uuid4()),
            label="Tenant profile",
            provider="bifrost",
            model="some-model",
            secret_id=uuid.uuid4(),
            params={"deployment_managed": "bifrost"},
        )


@pytest.mark.anyio
@pytest.mark.security
async def test_update_rejects_reserved_managed_identity() -> None:
    org_id = uuid.uuid4()
    profile = _managed_profile(org_id)
    profile.params = {}
    profile.secret_id = uuid.uuid4()
    service = ModelProfileService(MagicMock())
    with (
        patch.object(mp.credential_repo, "get_profile", new=AsyncMock(return_value=profile)),
        pytest.raises(BadRequestError, match="Deployment-managed identity is reserved"),
    ):
        await service.update_profile(
            _ctx(org_id), profile.id, ModelProfileUpdate(params={"deployment_managed": "bifrost"})
        )


@pytest.mark.anyio
@pytest.mark.security
@pytest.mark.parametrize("invalid_field", ["params", "secret_id", "model", "fallback_profile_ids"])
async def test_invalid_managed_profile_cannot_resolve_shared_credential(invalid_field: str) -> None:
    org_id = uuid.uuid4()
    profile = _managed_profile(org_id)
    invalid_values: dict[str, object] = {
        "params": {"deployment_managed": "bifrost", "temperature": 0.5},
        "secret_id": uuid.uuid4(),
        "model": "another-model",
        "fallback_profile_ids": [str(uuid.uuid4())],
    }
    setattr(profile, invalid_field, invalid_values[invalid_field])
    service = ModelProfileService(MagicMock())
    with (
        patch.object(mp.CurrencyService, "rates_for", new=AsyncMock(return_value={})),
        patch.object(service, "_bifrost_enabled", new=AsyncMock(return_value=True)),
        patch.object(mp, "bifrost_configured", return_value=True),
        patch.object(mp.settings, "BIFROST_API_KEY", SecretStr("test-key")),
        patch.object(mp.settings, "BIFROST_MODEL", "some-model"),
        pytest.raises(AuthorizationError, match="Invalid deployment-managed model profile"),
    ):
        await service.resolve_credential(org_id, profile)


@pytest.mark.anyio
async def test_reconcile_does_not_adopt_invalid_managed_profile() -> None:
    org_id = uuid.uuid4()
    invalid = _managed_profile(org_id)
    invalid.secret_id = uuid.uuid4()
    original_secret_id = invalid.secret_id
    db = MagicMock()
    db.scalars = AsyncMock(return_value=MagicMock(all=MagicMock(return_value=[invalid])))
    with patch.object(mp.settings, "BIFROST_MODEL", "some-model"):
        assert await _ensure_for_org(db, org_id)
    assert invalid.secret_id == original_secret_id
    created = db.add.call_args.args[0]
    assert created.id != invalid.id
    assert created.label != invalid.label
    assert created.secret_id is None
    assert created.params == {"deployment_managed": "bifrost"}
