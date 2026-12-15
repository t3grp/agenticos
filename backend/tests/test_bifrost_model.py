"""Deployment-managed Bifrost model (#509)."""

import uuid

import pytest

from app.agents.model_resolver import PROVIDERS, ResolvedCredential, build_model
from app.core.config import Settings
from app.core.exceptions import BadRequestError
from app.core.secret_kinds import ApiKeySecret
from app.db.models.credential import ModelProfile
from app.services.bifrost_model import is_managed


def test_bifrost_provider_has_no_org_editable_endpoint() -> None:
    spec = PROVIDERS["bifrost"]
    assert spec.base_url_param is None
    assert not spec.supports_base_url


def test_bifrost_builds_at_fixed_deployment_endpoint() -> None:
    credential = ResolvedCredential(
        provider="bifrost", secret=ApiKeySecret(api_key="test-key")
    )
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
    assert lacks_key(
        "bifrost", secret_id=None, base_url=None, runs_without_key=False, params={}
    )
    monkeypatch.setattr(settings, "BIFROST_API_KEY", None)
    assert lacks_key(
        "bifrost", secret_id=None, base_url=None, runs_without_key=False, params=managed
    )
