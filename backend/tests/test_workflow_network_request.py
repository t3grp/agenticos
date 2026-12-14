"""`network.request` node and the `network_targets` capability (#485 slice 4)."""

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError

from app.agents.capabilities._registry import CapabilityBuildContext
from app.agents.capabilities._registry import get as capability_get
from app.agents.capabilities.network_targets import (
    NETWORK_TARGETS_ENABLED_RESOURCE,
    NetworkTargetsConfig,
    _toolset,
)
from app.agents.deps import AgentDeps
from app.core.exceptions import AuthorizationError, BadRequestError
from app.core.permissions import AuthContext
from app.services.network_connections.http_target import (
    HttpTargetResponse,
    NetworkTargetUnavailable,
)
from app.workflows._registry import get as node_get
from app.workflows.contracts.results import Completed, Failed, Uncertain
from app.workflows.nodes.network_request import _handler as node

pytestmark = pytest.mark.anyio


def test_node_registration_and_availability_shape():
    definition = node_get("network.request", 1)
    assert definition.category == "network"
    assert definition.effect_kind == "write"
    assert definition.retry_guarantee == "at_least_once"
    assert definition.scopes == frozenset({"networks:use"})
    assert definition.available_for_organization is node.available_for_organization
    assert definition.resource_check is node.check_resources
    schema = node.NetworkRequestConfig.model_json_schema()
    assert schema["properties"]["target_id"]["x-resource"] == "network_target"


async def test_available_only_where_tailscale_is_on(monkeypatch):
    monkeypatch.setattr(node, "tailscale_enabled_for_org", AsyncMock(return_value=True))
    assert await node.available_for_organization(object(), uuid4())
    monkeypatch.setattr(node, "tailscale_enabled_for_org", AsyncMock(return_value=False))
    assert not await node.available_for_organization(object(), uuid4())


async def test_resource_check_refuses_unusable_and_non_http_targets(monkeypatch):
    ctx = AuthContext(user_id=uuid4(), organization_id=uuid4(), role="member")
    config = node.NetworkRequestConfig(target_id=uuid4())
    monkeypatch.setattr(
        node,
        "authorize_target_use",
        AsyncMock(side_effect=AuthorizationError(message="no")),
    )
    problems = await node.check_resources(object(), ctx, config)
    assert problems and problems[0][0] == "target_id"

    monkeypatch.setattr(
        node,
        "authorize_target_use",
        AsyncMock(return_value=SimpleNamespace(target=SimpleNamespace(service_type="ssh"))),
    )
    problems = await node.check_resources(object(), ctx, config)
    assert problems and "HTTP" in problems[0][1]

    monkeypatch.setattr(
        node,
        "authorize_target_use",
        AsyncMock(return_value=SimpleNamespace(target=SimpleNamespace(service_type="mcp"))),
    )
    assert await node.check_resources(object(), ctx, config) == []


async def test_handler_calls_as_run_principal(monkeypatch):
    auth = AuthContext(user_id=uuid4(), organization_id=uuid4(), role="member")
    monkeypatch.setattr(node.context, "current", lambda: SimpleNamespace(auth=auth))
    request = AsyncMock(
        return_value=HttpTargetResponse(
            status=200, headers={"X-A": ["1"]}, body=b"ok", truncated=True
        )
    )
    monkeypatch.setattr(node, "request_target", request)
    config = node.NetworkRequestConfig(target_id=uuid4())
    result = await node.handle(
        config,
        node.NetworkRequestInput(method="POST", path="/api", body={"a": 1}),
    )
    assert isinstance(result, Completed)
    assert result.output.status == 200 and result.output.truncated
    assert request.await_args.args[0] is auth
    assert request.await_args.kwargs["body"] == b'{"a": 1}'


async def test_handler_post_unavailable_is_uncertain_get_is_retryable(monkeypatch):
    auth = AuthContext(user_id=uuid4(), organization_id=uuid4(), role="member")
    monkeypatch.setattr(node.context, "current", lambda: SimpleNamespace(auth=auth))
    monkeypatch.setattr(node, "request_target", AsyncMock(side_effect=NetworkTargetUnavailable()))
    config = node.NetworkRequestConfig(target_id=uuid4())
    post = await node.handle(config, node.NetworkRequestInput(method="POST", path="/api"))
    assert isinstance(post, Uncertain)
    get = await node.handle(config, node.NetworkRequestInput(method="GET", path="/api"))
    assert isinstance(get, Failed) and get.error.retryable


def _build(config, resources):
    definition = capability_get("network_targets")
    return definition.builder(
        CapabilityBuildContext(
            binding=SimpleNamespace(capability_id="network_targets", config={}),
            config=config,
            resources=resources,
        )
    )


def test_capability_builder_needs_bound_targets_and_org_switch():
    bound = NetworkTargetsConfig(target_ids=[uuid4()])
    assert _build(bound, {}) is None
    assert _build(bound, {NETWORK_TARGETS_ENABLED_RESOURCE: False}) is None
    assert _build(NetworkTargetsConfig(), {NETWORK_TARGETS_ENABLED_RESOURCE: True}) is None
    built = _build(bound, {NETWORK_TARGETS_ENABLED_RESOURCE: True})
    assert built is not None and built.target_ids == tuple(bound.target_ids)


def test_capability_tool_is_side_effecting_and_always_approved():
    definition = capability_get("network_targets")
    assert definition.side_effecting
    (tool,) = definition.tools
    assert tool.id == "network_request"
    assert tool.side_effecting is True
    assert tool.read_only is False
    assert tool.always_requires_approval is True
    assert definition.scopes == frozenset({"networks:use"})


async def test_capability_tool_refuses_unbound_target_and_no_person():
    from pydantic_ai import RunContext
    from pydantic_ai.models.test import TestModel
    from pydantic_ai.usage import RunUsage

    from app.agents.capabilities.network_targets._toolset import (
        build_network_targets_toolset,
    )

    bound_id = uuid4()
    toolset = build_network_targets_toolset(target_ids=(bound_id,))
    tool = toolset.tools["network_request"]
    ctx = RunContext(
        deps=AgentDeps(organization_id=uuid4(), run_person=uuid4()),
        model=TestModel(),
        usage=RunUsage(),
    )
    # A target the binding does not name never reaches admission.
    assert await tool.function(ctx, target_id=uuid4()) == ("This network target is not available")
    anonymous = RunContext(
        deps=AgentDeps(organization_id=uuid4(), run_person=None),
        model=TestModel(),
        usage=RunUsage(),
    )
    assert await tool.function(anonymous, target_id=bound_id) == (
        "This network target is not available"
    )


async def test_resource_check_ignores_a_foreign_config_and_retry_is_at_least_once():
    ctx = AuthContext(user_id=uuid4(), organization_id=uuid4(), role="member")

    class Foreign(BaseModel):
        pass

    assert await node.check_resources(object(), ctx, Foreign()) == []
    assert node.retry_guarantee_for(None) == "at_least_once"
    assert node.retry_guarantee_for(node.NetworkRequestConfig(target_id=uuid4())) == (
        "at_least_once"
    )


@pytest.mark.security
async def test_handler_refuses_unconfigured_steps_and_forbidden_headers(monkeypatch):
    request = AsyncMock()
    monkeypatch.setattr(node, "request_target", request)
    config = node.NetworkRequestConfig(target_id=uuid4())
    step_input = node.NetworkRequestInput(path="/api")

    for bad_config, bad_input in ((None, step_input), (config, None), (None, None)):
        result = await node.handle(bad_config, bad_input)
        assert isinstance(result, Failed)
        assert result.error.code == "NETWORK_STEP_NOT_CONFIGURED"

    # Host names a destination the pinned target already fixes; it is refused
    # here rather than rewritten or forwarded.
    result = await node.handle(
        config,
        node.NetworkRequestInput(path="/api", headers={"Host": "evil.example"}),
    )
    assert isinstance(result, Failed)
    assert result.error.code == "NETWORK_REQUEST_REFUSED"
    assert not result.error.retryable

    result = await node.handle(
        config, node.NetworkRequestInput(method="GET", path="/api", body="x")
    )
    assert isinstance(result, Failed)
    assert result.error.code == "NETWORK_REQUEST_REFUSED"
    assert "GET" in result.error.message
    request.assert_not_awaited()


async def test_handler_string_body_keeps_caller_content_type_and_get_sends_none(monkeypatch):
    auth = AuthContext(user_id=uuid4(), organization_id=uuid4(), role="member")
    monkeypatch.setattr(node.context, "current", lambda: SimpleNamespace(auth=auth))
    request = AsyncMock(
        return_value=HttpTargetResponse(status=204, headers={}, body=b"", truncated=False)
    )
    monkeypatch.setattr(node, "request_target", request)
    config = node.NetworkRequestConfig(target_id=uuid4())

    result = await node.handle(
        config,
        node.NetworkRequestInput(
            method="POST",
            path="/api",
            headers={"Content-Type": "text/plain"},
            body="héllo",
        ),
    )
    assert isinstance(result, Completed) and result.output.status == 204
    assert request.await_args.kwargs["body"] == "héllo".encode()
    assert request.await_args.kwargs["headers"] == {"Content-Type": "text/plain"}

    result = await node.handle(config, node.NetworkRequestInput(method="GET", path="/api"))
    assert isinstance(result, Completed)
    assert request.await_args.kwargs["body"] == b""
    assert request.await_args.kwargs["headers"] == {}


@pytest.mark.security
async def test_handler_a_refused_request_is_a_plain_failure(monkeypatch):
    auth = AuthContext(user_id=uuid4(), organization_id=uuid4(), role="member")
    monkeypatch.setattr(node.context, "current", lambda: SimpleNamespace(auth=auth))
    monkeypatch.setattr(
        node,
        "request_target",
        AsyncMock(side_effect=BadRequestError(message="The path must stay inside this target")),
    )
    result = await node.handle(
        node.NetworkRequestConfig(target_id=uuid4()),
        node.NetworkRequestInput(method="POST", path="/admin"),
    )
    assert isinstance(result, Failed)
    assert result.error.code == "NETWORK_REQUEST_REFUSED"
    assert result.error.message == "The path must stay inside this target"
    assert not result.error.retryable


def test_capability_config_refuses_a_target_named_twice_and_caches_its_toolset():
    target_id = uuid4()
    with pytest.raises(ValidationError, match="named once"):
        NetworkTargetsConfig(target_ids=[target_id, target_id])
    built = _build(
        NetworkTargetsConfig(target_ids=[target_id]),
        {NETWORK_TARGETS_ENABLED_RESOURCE: True},
    )
    assert built is not None
    assert built.get_toolset() is built.get_toolset()


def _tool_ctx(deps):
    from pydantic_ai import RunContext
    from pydantic_ai.models.test import TestModel
    from pydantic_ai.usage import RunUsage

    return RunContext(deps=deps, model=TestModel(), usage=RunUsage())


@pytest.mark.security
async def test_capability_tool_refuses_without_org_or_when_impersonated(monkeypatch):
    request = AsyncMock()
    monkeypatch.setattr(_toolset, "request_target", request)
    bound_id = uuid4()
    tool = _toolset.build_network_targets_toolset(target_ids=(bound_id,)).tools["network_request"]
    for deps in (
        AgentDeps(organization_id=None, run_person=uuid4()),
        AgentDeps(organization_id=uuid4(), run_person=uuid4(), impersonated=True),
    ):
        assert await tool.function(_tool_ctx(deps), target_id=bound_id) == (
            "This network target is not available"
        )
    request.assert_not_awaited()


async def test_capability_tool_calls_as_the_run_person_and_returns_json(monkeypatch):
    org_id, person_id, bound_id = uuid4(), uuid4(), uuid4()
    auth = AuthContext(user_id=person_id, organization_id=org_id, role="member")

    @asynccontextmanager
    async def transaction():
        yield MagicMock()

    member_context = AsyncMock(return_value=auth)
    request = AsyncMock(
        return_value=HttpTargetResponse(
            status=201, headers={"X-A": ["1"]}, body=b'{"ok":true}', truncated=True
        )
    )
    monkeypatch.setattr(_toolset, "get_worker_db_context", transaction)
    monkeypatch.setattr(_toolset, "member_context", member_context)
    monkeypatch.setattr(_toolset, "request_target", request)
    tool = _toolset.build_network_targets_toolset(target_ids=(bound_id,)).tools["network_request"]
    ctx = _tool_ctx(AgentDeps(organization_id=org_id, run_person=person_id))

    answer = await tool.function(
        ctx, target_id=bound_id, path="/api/items", method="POST", body='{"a":1}'
    )
    assert json.loads(answer) == {
        "status": 201,
        "headers": {"X-A": ["1"]},
        "body": '{"ok":true}',
        "truncated": True,
    }
    assert member_context.await_args.kwargs == {
        "organization_id": org_id,
        "user_id": person_id,
    }
    assert request.await_args.args == (auth, bound_id)
    assert request.await_args.kwargs["headers"] == {"Content-Type": "application/json"}
    assert request.await_args.kwargs["body"] == b'{"a":1}'
    assert request.await_args.kwargs["max_bytes"] == _toolset.MAX_TOOL_RESPONSE_BYTES

    answer = await tool.function(ctx, target_id=bound_id, path="/api")
    assert json.loads(answer)["status"] == 201
    assert request.await_args.kwargs["headers"] == {}
    assert request.await_args.kwargs["body"] == b""


@pytest.mark.security
async def test_capability_tool_refuses_a_departed_member_and_surfaces_refusals(monkeypatch):
    org_id, person_id, bound_id = uuid4(), uuid4(), uuid4()

    @asynccontextmanager
    async def transaction():
        yield MagicMock()

    monkeypatch.setattr(_toolset, "get_worker_db_context", transaction)
    monkeypatch.setattr(_toolset, "member_context", AsyncMock(return_value=None))
    request = AsyncMock()
    monkeypatch.setattr(_toolset, "request_target", request)
    tool = _toolset.build_network_targets_toolset(target_ids=(bound_id,)).tools["network_request"]
    ctx = _tool_ctx(AgentDeps(organization_id=org_id, run_person=person_id))
    assert await tool.function(ctx, target_id=bound_id) == ("This network target is not available")
    request.assert_not_awaited()

    auth = AuthContext(user_id=person_id, organization_id=org_id, role="member")
    monkeypatch.setattr(_toolset, "member_context", AsyncMock(return_value=auth))
    monkeypatch.setattr(
        _toolset,
        "request_target",
        AsyncMock(side_effect=BadRequestError(message="The path must stay inside this target")),
    )
    assert await tool.function(ctx, target_id=bound_id, path="/admin") == (
        "The path must stay inside this target"
    )
