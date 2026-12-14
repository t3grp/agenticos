"""Probe/request a pinned HTTP target through a mocked broker (#485 slice 4).

No test dials anything: the child is scripted, admission is faked at the
`authorize_target_use` seam (its own matrix is covered by the target service
tests), and what is asserted is the pinning, confinement, audit shape and
fail-closed behaviour around it.
"""

import asyncio
import base64
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.core.config import settings
from app.core.exceptions import AuthorizationError, BadRequestError
from app.core.permissions import AuthContext
from app.core.vault import seal
from app.repositories import network_connection_repo
from app.services.network_connections import http_target
from app.services.network_connections.authority import AuthorizedNetworkTarget
from app.services.network_connections.http_target import (
    NetworkTargetUnavailable,
    headers_problem,
    path_problem,
    probe_target,
    request_target,
    scheme_for,
)
from app.services.network_connections.secrets import connection_scope
from tests.network_connection_fixtures import network_row

pytestmark = [pytest.mark.anyio, pytest.mark.security]


class FakeNode:
    """Stands in for the broker child: records frames, answers by script."""

    def __init__(self, answer) -> None:
        self.stdout = asyncio.StreamReader()
        self.stdin = self
        self.sent: list[dict] = []
        self.answer = answer

    def write(self, data: bytes) -> None:
        frame = json.loads(data)
        self.sent.append(frame)
        for reply in self.answer(frame):
            self.stdout.feed_data(json.dumps(reply).encode() + b"\n")

    async def drain(self) -> None:
        return None


def _answer(status=200, body=b"hello", *, failed=None, truncated=False):
    def answer(frame):
        if frame["type"] == "start":
            return [{"type": "http_ready"}]
        if frame["type"] == "http_request":
            if failed is not None:
                return [{"type": "failed", "id": frame["id"], "code": failed}]
            return [
                {
                    "type": "http_response",
                    "id": frame["id"],
                    "status": status,
                    "headers": {"Content-Type": ["text/plain"]},
                },
                {
                    "type": "data",
                    "id": frame["id"],
                    "data": base64.b64encode(body).decode(),
                },
                {"type": "done", "id": frame["id"], "truncated": truncated},
            ]
        return []

    return answer


@pytest.fixture
def env(monkeypatch):
    row = network_row(
        scope="org",
        visibility="org",
        desired_state="active",
        auth_state="authenticated",
        peers=[{"id": "peer-1"}],
    )
    sealed = seal(
        json.dumps({"state": {"_machinekey": "a2V5"}}),
        scope=connection_scope(row),
        key_version=1,
    )
    row.state_payload = sealed.ciphertext
    row.secret_key_version = sealed.key_version
    target = SimpleNamespace(
        id=uuid4(),
        connection_id=row.id,
        peer_id="peer-1",
        service_type="https",
        port=8443,
        path_prefix="/api",
        allowed_actions=["probe", "request"],
    )
    ctx = AuthContext(user_id=uuid4(), organization_id=row.organization_id, role="member")
    audits: list[dict] = []

    @asynccontextmanager
    async def transaction():
        yield MagicMock()

    async def record_audit(db, **kwargs):
        audits.append(kwargs)
        return MagicMock()

    monkeypatch.setattr(http_target, "get_worker_db_context", transaction)
    monkeypatch.setattr(http_target, "record_audit", record_audit)
    monkeypatch.setattr(settings, "TAILSCALE_ENABLED", True)
    monkeypatch.setattr(
        http_target,
        "authorize_target_use",
        AsyncMock(return_value=AuthorizedNetworkTarget(target=target, connection=row)),
    )
    for name, mock in {
        "get_by_id": AsyncMock(return_value=row),
        "claim_lease": AsyncMock(return_value=row),
        "renew_lease": AsyncMock(return_value=True),
        "release_lease": AsyncMock(return_value=True),
        "update": AsyncMock(return_value=row),
    }.items():
        monkeypatch.setattr(network_connection_repo, name, mock)
    monkeypatch.setattr(http_target.NetworkTargetClient, "available", lambda self: True)
    monkeypatch.setattr(http_target.NetworkTargetClient, "_stop", AsyncMock())

    def start(answer):
        node = FakeNode(answer)
        monkeypatch.setattr(http_target.NetworkTargetClient, "spawn", AsyncMock(return_value=node))
        return node

    return SimpleNamespace(row=row, target=target, ctx=ctx, audits=audits, start=start)


async def test_probe_any_status_is_reachable_and_audited_without_contents(env):
    node = env.start(_answer(status=503, body=b"down for maintenance"))
    result = await probe_target(env.ctx, env.target.id)

    assert result.reachable and result.status == 503
    start = node.sent[0]
    assert start["mode"] == "http"
    assert start["http"] == {
        "peer_id": "peer-1",
        "scheme": "https",
        "port": 8443,
        "path_prefix": "/api",
    }
    request = next(frame for frame in node.sent if frame["type"] == "http_request")
    assert request["method"] == "GET" and request["path"] == "/api"
    assert request["max_bytes"] == http_target.PROBE_MAX_BYTES
    (audit,) = env.audits
    assert audit["action"] == "network_target.probe"
    assert audit["actor_user_id"] == env.ctx.user_id
    assert audit["details"]["result"] == "reachable"
    assert audit["details"]["connection_id"] == str(env.row.id)
    assert "path" not in audit["details"] and "headers" not in audit["details"]


async def test_probe_unreachable_answers_false_not_an_error(env):
    env.start(_answer(failed="unreachable"))
    result = await probe_target(env.ctx, env.target.id)
    assert not result.reachable and result.status is None
    assert env.audits[0]["details"]["result"] == "unreachable"


async def test_request_round_trips_and_readmits_before_sending(env):
    node = env.start(_answer(status=201, body=b'{"ok":true}'))
    response = await request_target(
        env.ctx,
        env.target.id,
        method="POST",
        path="/api/items?x=1",
        headers={"Authorization": "Bearer caller-token"},
        body=b'{"a":1}',
    )
    assert response.status == 201 and response.body == b'{"ok":true}'
    request = next(frame for frame in node.sent if frame["type"] == "http_request")
    assert base64.b64decode(request["body_b64"]) == b'{"a":1}'
    # Admission ran before open and again on renewals around the request.
    assert http_target.authorize_target_use.await_count >= 2
    (audit,) = env.audits
    assert audit["action"] == "network_target.request"
    assert audit["details"]["result"] == "answered"
    assert "caller-token" not in json.dumps(audit, default=str)


async def test_request_refusals_are_generic_and_audited(env, monkeypatch):
    env.start(_answer())
    monkeypatch.setattr(
        http_target,
        "authorize_target_use",
        AsyncMock(side_effect=AuthorizationError(message="This network target is not available")),
    )
    with pytest.raises(AuthorizationError, match="not available"):
        await request_target(env.ctx, env.target.id, method="GET", path="/api")
    assert env.audits[0]["details"]["result"] == "refused"


async def test_request_outside_prefix_never_reaches_the_broker(env):
    node = env.start(_answer())
    with pytest.raises(BadRequestError, match="inside this target"):
        await request_target(env.ctx, env.target.id, method="GET", path="/admin")
    assert not any(frame["type"] == "http_request" for frame in node.sent)


async def test_non_http_service_is_refused(env):
    env.target.service_type = "ssh"
    env.start(_answer())
    with pytest.raises(AuthorizationError, match="not available"):
        await request_target(env.ctx, env.target.id, method="GET", path="/api")


async def test_mcp_target_takes_post_json_rpc_only(env):
    env.target.service_type = "mcp"
    env.target.port = 443
    node = env.start(_answer(body=b'{"jsonrpc":"2.0","result":{}}'))
    response = await request_target(
        env.ctx,
        env.target.id,
        method="POST",
        path="/api",
        headers={"Content-Type": "application/json"},
        body=b'{"jsonrpc":"2.0","method":"tools/list","id":1}',
    )
    assert response.status == 200
    assert node.sent[0]["http"]["scheme"] == "https"
    with pytest.raises(BadRequestError, match="POST"):
        await request_target(env.ctx, env.target.id, method="GET", path="/api")


async def test_failed_request_is_generic_unavailable(env):
    env.start(_answer(failed="tls_failed"))
    with pytest.raises(NetworkTargetUnavailable):
        await request_target(env.ctx, env.target.id, method="GET", path="/api")
    assert env.audits[0]["details"]["result"] == "tls_failed"


def test_path_confinement():
    assert path_problem("/api", "/api") is None
    assert path_problem("/api/items?x=1", "/api") is None
    assert path_problem("/anything", None) is None
    for raw in (
        "/apix",
        "/other",
        "//evil.example/api",
        "https://evil.example/api",
        "/api/../secret",
        "/api/%2e%2e/secret",
        "/api\\items",
        "api/items",
        "",
    ):
        assert path_problem(raw, "/api") is not None, raw


def test_header_rules():
    assert headers_problem({"Authorization": "Bearer x"}) is None
    assert headers_problem({"Content-Type": "application/json"}) is None
    for headers in (
        {"Host": "evil.example"},
        {"Content-Length": "3"},
        {"Connection": "keep-alive"},
        {"X-Test": "a\r\nInjected: 1"},
        {"Bad Name": "x"},
    ):
        assert headers_problem(headers) is not None, headers


def test_scheme_for():
    assert scheme_for("https", 8443) == "https"
    assert scheme_for("http", 443) == "http"
    assert scheme_for("mcp", 443) == "https"
    assert scheme_for("mcp", 8080) == "http"
