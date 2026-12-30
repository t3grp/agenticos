"""Managed Bifrost model (#509) and per-organization keys (#550)."""

import uuid
from types import SimpleNamespace
from typing import Annotated, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import Field, SecretStr

from app.agents.factory import _output_type
from app.agents.model_resolver import PROVIDERS, ResolvedCredential, build_model
from app.core.config import Settings
from app.core.exceptions import AuthorizationError, BadRequestError, ConfigurationError
from app.core.permissions import AuthContext, OrgRoleName
from app.core.secret_kinds import ApiKeySecret, NoSecret, seal_secret
from app.core.vault import VaultScope
from app.db.models.credential import ModelProfile
from app.db.models.organization_secret import OrganizationSecret
from app.schemas.model_profile import ModelProfileUpdate
from app.services import bifrost_model as bm
from app.services import model_profile as mp
from app.services.bifrost_model import is_managed
from app.services.model_profile import ModelProfileService, usable_for_agents
from app.services.proactive._nightly import NightlyReading
from app.services.proactive._overview import SortedChats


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


@pytest.mark.security
def test_managed_bifrost_keyed_by_org_secret_or_deployment(monkeypatch) -> None:
    from app.agents.model_resolver import lacks_key
    from app.core.config import settings

    managed = {"deployment_managed": "bifrost"}
    monkeypatch.setattr(settings, "BIFROST_API_KEY", SecretStr("test-key"))
    monkeypatch.setattr(settings, "BIFROST_MODEL", "some-model")
    # Deployment fallback alone keys it.
    assert not lacks_key(
        "bifrost", secret_id=None, base_url=None, runs_without_key=False, params=managed
    )
    # Unmanaged bifrost profile still needs its own vault key.
    assert lacks_key("bifrost", secret_id=None, base_url=None, runs_without_key=False, params={})
    monkeypatch.setattr(settings, "BIFROST_API_KEY", None)
    assert lacks_key(
        "bifrost", secret_id=None, base_url=None, runs_without_key=False, params=managed
    )
    # The organization's own bound key keys it with no deployment key (#550).
    assert not lacks_key(
        "bifrost", secret_id=uuid.uuid4(), base_url=None, runs_without_key=False, params=managed
    )
    # No model configured: nothing runs, whatever keys exist.
    monkeypatch.setattr(settings, "BIFROST_MODEL", None)
    assert lacks_key(
        "bifrost", secret_id=uuid.uuid4(), base_url=None, runs_without_key=False, params=managed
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
        params={"deployment_managed": "bifrost"},
    )


def _ctx(org_id: uuid.UUID) -> AuthContext:
    return AuthContext(user_id=uuid.uuid4(), organization_id=org_id, role=OrgRoleName.OWNER)


@pytest.mark.security
def test_bifrost_refuses_a_non_api_key_secret() -> None:
    credential = ResolvedCredential(provider="bifrost", secret=NoSecret())
    with pytest.raises(BadRequestError):
        build_model(credential, "some-model")


def test_managed_profile_usable_when_keyed_from_either_source(monkeypatch) -> None:
    profile = _managed_profile(uuid.uuid4())
    monkeypatch.setattr(mp.settings, "BIFROST_API_KEY", SecretStr("test-key"))
    monkeypatch.setattr(mp.settings, "BIFROST_MODEL", "some-model")
    assert usable_for_agents(profile) is True
    monkeypatch.setattr(mp.settings, "BIFROST_API_KEY", None)
    assert usable_for_agents(profile) is False
    profile.secret_id = uuid.uuid4()
    assert usable_for_agents(profile) is True


@pytest.mark.anyio
async def test_list_profiles_hides_managed_when_not_keyed(monkeypatch) -> None:
    org_id = uuid.uuid4()
    managed = _managed_profile(org_id)
    service = ModelProfileService(MagicMock())
    monkeypatch.setattr(mp.settings, "BIFROST_MODEL", "some-model")
    monkeypatch.setattr(mp.settings, "BIFROST_API_KEY", None)
    with patch.object(mp.credential_repo, "list_profiles", new=AsyncMock(return_value=[managed])):
        assert await service.list_profiles(_ctx(org_id)) == []
        # An organization key makes it visible with no deployment key (#550).
        managed.secret_id = uuid.uuid4()
        org = SimpleNamespace(bifrost_model_enabled=True)
        with patch.object(mp.organization_repo, "get_by_id", new=AsyncMock(return_value=org)):
            assert await service.list_profiles(_ctx(org_id)) == [managed]


@pytest.mark.anyio
async def test_list_profiles_shows_managed_when_configured_and_enabled(monkeypatch) -> None:
    org_id = uuid.uuid4()
    managed = _managed_profile(org_id)
    service = ModelProfileService(MagicMock())
    org = SimpleNamespace(bifrost_model_enabled=True)
    monkeypatch.setattr(mp.settings, "BIFROST_MODEL", "some-model")
    monkeypatch.setattr(mp.settings, "BIFROST_API_KEY", SecretStr("deployment-key"))
    with (
        patch.object(mp.credential_repo, "list_profiles", new=AsyncMock(return_value=[managed])),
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


def _org_secret(org_id: uuid.UUID, api_key: str = "org-key-1234") -> OrganizationSecret:
    sealed = seal_secret(ApiKeySecret(api_key=api_key), scope=VaultScope.organization(org_id))
    return OrganizationSecret(
        id=uuid.uuid4(),
        organization_id=org_id,
        name=bm.SECRET_NAME,
        kind="api_key",
        purpose="bifrost",
        visibility="org",
        usage_scope="organization",
        sealed_secret=sealed.ciphertext,
        hint=sealed.hint,
        key_version=sealed.key_version,
    )


@pytest.mark.anyio
async def test_resolve_credential_managed_paths(monkeypatch) -> None:
    org_id = uuid.uuid4()
    managed = _managed_profile(org_id)
    service = ModelProfileService(MagicMock())
    rates = AsyncMock(return_value={})
    monkeypatch.setattr(mp.settings, "BIFROST_MODEL", "some-model")
    monkeypatch.setattr(mp.settings, "BIFROST_API_KEY", None)
    enabled = AsyncMock(return_value=SimpleNamespace(bifrost_model_enabled=True))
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
        # Enabled, no organization key, no deployment key: configuration error.
        with (
            patch.object(mp.organization_repo, "get_by_id", new=enabled),
            pytest.raises(ConfigurationError),
        ):
            await service.resolve_credential(org_id, managed)
        # Deployment fallback at the fixed endpoint.
        monkeypatch.setattr(mp.settings, "BIFROST_API_KEY", SecretStr("deployment-key"))
        with patch.object(mp.organization_repo, "get_by_id", new=enabled):
            resolved = await service.resolve_credential(org_id, managed)
        assert isinstance(resolved.secret, ApiKeySecret)
        assert resolved.secret.api_key.get_secret_value() == "deployment-key"
        assert resolved.credential_id is None
        # The organization's own key is preferred over the fallback (#550).
        secret = _org_secret(org_id)
        managed.secret_id = secret.id
        with (
            patch.object(mp.organization_repo, "get_by_id", new=enabled),
            patch.object(mp.organization_secret_repo, "get", new=AsyncMock(return_value=secret)),
        ):
            resolved = await service.resolve_credential(org_id, managed)
        assert isinstance(resolved.secret, ApiKeySecret)
        assert resolved.secret.api_key.get_secret_value() == "org-key-1234"
        assert resolved.credential_id == secret.id
        # A bound row that is not a valid organization key refuses rather
        # than silently spending the deployment fallback.
        secret.purpose = "openai"
        with (
            patch.object(mp.organization_repo, "get_by_id", new=enabled),
            patch.object(mp.organization_secret_repo, "get", new=AsyncMock(return_value=secret)),
            pytest.raises(BadRequestError),
        ):
            await service.resolve_credential(org_id, managed)
        # Enabled but no model configured on this deployment: refused before
        # any key is unsealed.
        monkeypatch.setattr(mp.settings, "BIFROST_MODEL", None)
        with (
            patch.object(mp.organization_repo, "get_by_id", new=enabled),
            pytest.raises(ConfigurationError, match="BIFROST_MODEL"),
        ):
            await service.resolve_credential(org_id, managed)
        monkeypatch.setattr(mp.settings, "BIFROST_MODEL", "some-model")
        # A bound row whose sealed payload is not an API key refuses too.
        secret.purpose = "bifrost"
        with (
            patch.object(mp.organization_repo, "get_by_id", new=enabled),
            patch.object(mp.organization_secret_repo, "get", new=AsyncMock(return_value=secret)),
            patch.object(mp, "unseal_secret", return_value=NoSecret()),
            pytest.raises(BadRequestError, match="not an API key"),
        ):
            await service.resolve_credential(org_id, managed)
    assert resolved.provider == "bifrost"
    assert resolved.profile_id == managed.id
    assert resolved.base_url == mp.settings.BIFROST_BASE_URL


@pytest.mark.anyio
async def test_bifrost_request_carries_virtual_key_header() -> None:
    """Gateway reads the virtual key from x-bf-vk, not Bearer (#535)."""
    import json

    import httpx2
    from pydantic_ai import Agent
    from pydantic_ai.providers.openai_compatible import OpenAICompatibleProvider

    sent: list[httpx2.Request] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        body = {
            "id": "chat-test",
            "object": "chat.completion",
            "created": 1,
            "model": "some-model",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        return httpx2.Response(
            200, content=json.dumps(body), headers={"content-type": "application/json"}
        )

    credential = ResolvedCredential(
        provider="bifrost", secret=ApiKeySecret(api_key="dummy-virtual-key")
    )
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as transport:
        with patch.object(OpenAICompatibleProvider, "_get_http_client", return_value=transport):
            model = build_model(credential, "some-model")
        await Agent(model).run("hello")

    assert sent[0].headers["x-bf-vk"] == "dummy-virtual-key"
    assert sent[0].headers["authorization"] == "Bearer dummy-virtual-key"


async def _bifrost_requests(
    model_name: str, output_type: Any, answer: str, *, by_tool: bool = False
) -> tuple[list, object]:
    """What the gateway is sent for a typed answer, and what the agent makes of `answer`.

    `by_tool` answers with a call to the output tool rather than in the message.
    """
    import json

    import httpx2
    from pydantic_ai import Agent
    from pydantic_ai.providers.openai_compatible import OpenAICompatibleProvider

    sent: list = []
    call = {
        "id": "c1",
        "type": "function",
        "function": {"name": "final_result", "arguments": answer},
    }
    message = (
        {"role": "assistant", "content": None, "tool_calls": [call]}
        if by_tool
        else {"role": "assistant", "content": answer}
    )

    def respond(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        body = {
            "id": "chat-test",
            "object": "chat.completion",
            "created": 1,
            "model": model_name,
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": "tool_calls" if by_tool else "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        return httpx2.Response(
            200, content=json.dumps(body), headers={"content-type": "application/json"}
        )

    credential = ResolvedCredential(
        provider="bifrost", secret=ApiKeySecret(api_key="dummy-virtual-key")
    )
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as transport:
        with patch.object(OpenAICompatibleProvider, "_get_http_client", return_value=transport):
            model = build_model(credential, model_name)
        agent = Agent(model, output_type=output_type)

        @agent.tool_plain
        def look_up(words: Annotated[list[str], Field(max_length=3)]) -> str:
            return "nothing"

        result = await agent.run("hello")
    return sent, result.output


def _keywords(node: object) -> set[str]:
    """Every key of a JSON schema, at any depth."""
    if isinstance(node, dict):
        return set(node) | {key for value in node.values() for key in _keywords(value)}
    if isinstance(node, list):
        return {key for item in node for key in _keywords(item)}
    return set()


# What Claude's structured outputs answer 400 to, whatever the value.
_REFUSED_BY_CLAUDE = {
    "maxItems",
    "uniqueItems",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
}


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("output_type", "answer"),
    [
        (
            SortedChats,
            '{"groups": [{"existing": null, "name": "Lisbon", "why": "One trip.", "chats": [1, 2]}]}',
        ),
        (NightlyReading, '{"repeats": [], "profile": null, "starters": []}'),
    ],
)
async def test_bifrost_leaves_out_the_answer_limits_claude_refuses(
    output_type: type, answer: str
) -> None:
    """Claude answers 400 to a list limit in the answer schema, so grouping never ran."""
    assert "maxItems" in _keywords(output_type.model_json_schema())

    sent, output = await _bifrost_requests("anthropic/claude-sonnet-5-5", output_type, answer)

    assert isinstance(output, output_type)
    schema = sent[0]["response_format"]["json_schema"]["schema"]
    assert not _keywords(schema) & _REFUSED_BY_CLAUDE
    # The tools of the same request keep theirs: Claude takes them there.
    assert "maxItems" in _keywords(sent[0]["tools"])


@pytest.mark.anyio
async def test_bifrost_still_checks_an_answer_against_the_limits_it_left_out() -> None:
    from pydantic_ai.exceptions import UnexpectedModelBehavior

    group = '{"existing": null, "name": "Lisbon", "why": "One trip.", "chats": [1]}'
    too_many = f'{{"groups": [{", ".join([group] * 13)}]}}'
    with pytest.raises(UnexpectedModelBehavior):
        await _bifrost_requests("anthropic/claude-sonnet-5-5", SortedChats, too_many)


@pytest.mark.anyio
async def test_bifrost_keeps_the_entries_of_an_answer_with_open_keys() -> None:
    """Claude's native output closes such an object, and the entries were lost without an error."""
    prices = {"type": "object", "additionalProperties": {"type": "number"}}
    outputs, _ = _output_type(
        {"type": "object", "properties": {"prices": prices}, "required": ["prices"]}
    )
    assert isinstance(outputs, list)

    sent, output = await _bifrost_requests(
        "anthropic/claude-sonnet-5-5", outputs[0], '{"prices": {"tea": 2.5}}', by_tool=True
    )

    assert output == {"prices": {"tea": 2.5}}
    assert "response_format" not in sent[0]
    answer = next(t for t in sent[0]["tools"] if t["function"]["name"] == "final_result")
    asked = answer["function"]["parameters"]["properties"]["prices"]
    assert asked["additionalProperties"] == {"type": "number"}


def test_bifrost_leaves_other_models_schemas_alone() -> None:
    from pydantic_ai.profiles.openai import OpenAIJsonSchemaTransformer

    credential = ResolvedCredential(provider="bifrost", secret=ApiKeySecret(api_key="test-key"))
    model = build_model(credential, "openai/gpt-6-luna")
    assert model.profile.get("json_schema_transformer") is OpenAIJsonSchemaTransformer


# Per-organization keys (#550): status, set/rotate, remove, reconcile.


class _Scalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)

    def one_or_none(self):
        return self._rows[0] if self._rows else None


def _fake_db(*results):
    db = MagicMock()
    db.scalars = AsyncMock(side_effect=[_Scalars(rows) for rows in results])
    db.flush = AsyncMock()
    db.commit = AsyncMock()
    db.add = MagicMock()
    return db


@pytest.mark.anyio
async def test_key_status_sources(monkeypatch) -> None:
    org_id = uuid.uuid4()
    profile = _managed_profile(org_id)
    secret = _org_secret(org_id)
    monkeypatch.setattr(bm.settings, "BIFROST_API_KEY", SecretStr("deployment-key"))
    # No profile yet: the deployment fallback is the source.
    status = await bm.key_status(_fake_db([]), org_id)
    assert status.source == "deployment" and status.hint is None
    # Profile without a bound key: still the fallback.
    status = await bm.key_status(_fake_db([profile]), org_id)
    assert status.source == "deployment"
    # Bound valid organization key: the organization's, with its hint.
    profile.secret_id = secret.id
    status = await bm.key_status(_fake_db([profile], [secret]), org_id)
    assert status.source == "organization" and status.hint == secret.hint
    # Bound wrong-purpose row: not spent, fallback reported.
    secret.purpose = "openai"
    status = await bm.key_status(_fake_db([profile], [secret]), org_id)
    assert status.source == "deployment" and status.secret is None
    # No deployment key and no organization key: none.
    monkeypatch.setattr(bm.settings, "BIFROST_API_KEY", None)
    profile.secret_id = None
    status = await bm.key_status(_fake_db([profile]), org_id)
    assert status.source == "none"


@pytest.mark.anyio
async def test_key_sources_batch(monkeypatch) -> None:
    org_a, org_b = uuid.uuid4(), uuid.uuid4()
    profile_a = _managed_profile(org_a)
    secret = _org_secret(org_a)
    profile_a.secret_id = secret.id
    profile_b = _managed_profile(org_b)
    monkeypatch.setattr(bm.settings, "BIFROST_API_KEY", None)
    sources = await bm.key_sources(_fake_db([profile_a, profile_b], [secret]), [org_a, org_b])
    assert sources == {org_a: "organization", org_b: "none"}


@pytest.mark.anyio
async def test_ensure_provisions_with_model_but_no_deployment_key(monkeypatch) -> None:
    org_id = uuid.uuid4()
    monkeypatch.setattr(bm.settings, "BIFROST_MODEL", "some-model")
    monkeypatch.setattr(bm.settings, "BIFROST_API_KEY", None)
    db = _fake_db([])
    assert await bm.ensure_bifrost_profiles(db, org_id) == 1
    db.add.assert_called_once()
    added = db.add.call_args.args[0]
    assert is_managed(added) and added.secret_id is None and added.base_url is None
    # No model: nothing provisions, whatever keys exist.
    monkeypatch.setattr(bm.settings, "BIFROST_MODEL", None)
    assert await bm.ensure_bifrost_profiles(_fake_db([]), org_id) == 0


@pytest.mark.anyio
async def test_reconcile_preserves_valid_org_key_and_clears_stale(monkeypatch) -> None:
    org_id = uuid.uuid4()
    profile = _managed_profile(org_id)
    secret = _org_secret(org_id)
    profile.secret_id = secret.id
    monkeypatch.setattr(bm.settings, "BIFROST_MODEL", "some-model")
    db = _fake_db([profile], [secret])
    assert await bm._ensure_for_org(db, org_id) is False
    assert profile.secret_id == secret.id
    secret.purpose = "openai"
    db = _fake_db([profile], [secret])
    assert await bm._ensure_for_org(db, org_id) is True
    assert profile.secret_id is None


@pytest.mark.anyio
async def test_set_org_key_creates_binds_and_audits_without_value(monkeypatch) -> None:
    org_id = uuid.uuid4()
    profile = _managed_profile(org_id)
    created = _org_secret(org_id)
    monkeypatch.setattr(bm.settings, "BIFROST_MODEL", "some-model")
    secrets = MagicMock()
    secrets.create = AsyncMock(return_value=created)
    audit = AsyncMock()
    db = _fake_db([])
    with (
        patch.object(bm, "ensure_bifrost_profiles", new=AsyncMock(return_value=0)),
        patch.object(bm, "managed_profile", new=AsyncMock(return_value=profile)),
        patch.object(
            bm,
            "key_status",
            new=AsyncMock(return_value=bm.BifrostKeyStatus(source="none", profile=profile)),
        ),
        patch(
            "app.services.organization_secret.OrganizationSecretService",
            return_value=secrets,
        ),
        patch.object(bm, "record_audit", new=audit),
    ):
        status = await bm.set_org_key(db, _ctx(org_id), SecretStr("org-key-1234"))
    assert status.source == "organization" and status.hint == created.hint
    assert profile.secret_id == created.id
    create_kwargs = secrets.create.call_args.kwargs
    assert create_kwargs["name"] == bm.SECRET_NAME
    assert create_kwargs["purpose"] == "bifrost"
    assert create_kwargs["visibility"].value == "org"
    assert create_kwargs["endpoints"] == []
    assert audit.call_args.kwargs["action"] == "organization.bifrost_key_set"
    assert "org-key-1234" not in str(audit.call_args)


@pytest.mark.anyio
async def test_set_org_key_rotates_bound_key(monkeypatch) -> None:
    org_id = uuid.uuid4()
    profile = _managed_profile(org_id)
    existing = _org_secret(org_id)
    profile.secret_id = existing.id
    monkeypatch.setattr(bm.settings, "BIFROST_MODEL", "some-model")
    secrets = MagicMock()
    secrets.update = AsyncMock(return_value=existing)
    audit = AsyncMock()
    with (
        patch.object(bm, "ensure_bifrost_profiles", new=AsyncMock(return_value=0)),
        patch.object(bm, "managed_profile", new=AsyncMock(return_value=profile)),
        patch.object(
            bm,
            "key_status",
            new=AsyncMock(
                return_value=bm.BifrostKeyStatus(
                    source="organization", hint=existing.hint, profile=profile, secret=existing
                )
            ),
        ),
        patch(
            "app.services.organization_secret.OrganizationSecretService",
            return_value=secrets,
        ),
        patch.object(bm, "record_audit", new=audit),
    ):
        db = MagicMock()
        db.flush = AsyncMock()
        status = await bm.set_org_key(db, _ctx(org_id), SecretStr("org-key-9999"))
    assert status.source == "organization"
    secrets.update.assert_awaited_once()
    assert secrets.update.call_args.args[1] == existing.id
    assert audit.call_args.kwargs["action"] == "organization.bifrost_key_rotated"


@pytest.mark.anyio
async def test_remove_org_key_unbinds_deletes_and_fallback_resumes(monkeypatch) -> None:
    org_id = uuid.uuid4()
    profile = _managed_profile(org_id)
    secret = _org_secret(org_id)
    profile.secret_id = secret.id
    monkeypatch.setattr(bm.settings, "BIFROST_API_KEY", SecretStr("deployment-key"))
    secrets = MagicMock()
    secrets.delete = AsyncMock()
    audit = AsyncMock()
    db = MagicMock()
    db.flush = AsyncMock()
    with (
        patch.object(
            bm,
            "key_status",
            new=AsyncMock(
                return_value=bm.BifrostKeyStatus(
                    source="organization", hint=secret.hint, profile=profile, secret=secret
                )
            ),
        ),
        patch(
            "app.services.organization_secret.OrganizationSecretService",
            return_value=secrets,
        ),
        patch.object(bm, "record_audit", new=audit),
    ):
        status = await bm.remove_org_key(db, _ctx(org_id))
    assert profile.secret_id is None
    secrets.delete.assert_awaited_once()
    assert secrets.delete.call_args.args[1] == secret.id
    assert status.source == "deployment"
    assert audit.call_args.kwargs["action"] == "organization.bifrost_key_removed"


@pytest.mark.anyio
async def test_org_key_management_needs_org_settings(monkeypatch) -> None:
    org_id = uuid.uuid4()
    monkeypatch.setattr(bm.settings, "BIFROST_MODEL", "some-model")
    member = AuthContext(user_id=uuid.uuid4(), organization_id=org_id, role=OrgRoleName.MEMBER)
    with pytest.raises(AuthorizationError):
        await bm.set_org_key(MagicMock(), member, SecretStr("org-key-1234"))
    with pytest.raises(AuthorizationError):
        await bm.remove_org_key(MagicMock(), member)


def test_bifrost_key_schemas_never_carry_a_value_back() -> None:
    from pydantic import ValidationError

    from app.schemas.organization import BifrostKeyRead, BifrostKeyUpdate

    read = BifrostKeyRead(key_source="organization", hint="1234")
    assert read.model_dump() == {"key_source": "organization", "hint": "1234"}
    with pytest.raises(ValidationError):
        BifrostKeyUpdate(api_key="short")
    # BaseSchema strips surrounding whitespace before the value is sealed.
    assert BifrostKeyUpdate(api_key=" org-key-1234 ").api_key.get_secret_value() == "org-key-1234"
    update = BifrostKeyUpdate(api_key="org-key-1234")
    assert "org-key-1234" not in repr(update)
