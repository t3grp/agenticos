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


def _client(env, action="request"):
    return http_target.NetworkTargetClient(ctx=env.ctx, target_id=env.target.id, action=action)


async def _opened(env, answer=None):
    node = env.start(answer or _answer())
    client = _client(env)
    await client.open()
    return client, node


async def _wait_failure(client):
    for _ in range(200):
        if client._failure is not None:
            return client._failure
        await asyncio.sleep(0.01)
    raise AssertionError("the client never failed")


def _frames(start_frames, request_frames=()):
    def answer(frame):
        if frame["type"] == "start":
            return list(start_frames)
        if frame["type"] == "http_request":
            return [
                {**reply, "id": frame["id"]} if reply.get("id") == "request" else reply
                for reply in request_frames
            ]
        return []

    return answer


async def test_probe_refusal_is_audited_without_a_connection(env, monkeypatch):
    monkeypatch.setattr(
        http_target,
        "authorize_target_use",
        AsyncMock(side_effect=AuthorizationError(message="This network target is not available")),
    )
    env.start(_answer())
    with pytest.raises(AuthorizationError, match="not available"):
        await probe_target(env.ctx, env.target.id)
    (audit,) = env.audits
    assert audit["action"] == "network_target.probe"
    assert audit["details"] == {"operation": "probe", "result": "refused", "method": "GET"}


async def test_audit_omits_absent_connection_method_and_status(env):
    await http_target._audit(
        env.ctx,
        target_id=env.target.id,
        connection_id=None,
        operation="probe",
        result="refused",
    )
    (audit,) = env.audits
    assert audit["details"] == {"operation": "probe", "result": "refused"}
    assert audit["target_id"] == str(env.target.id)


async def test_open_refuses_when_disabled_or_broker_missing(env, monkeypatch):
    env.start(_answer())
    monkeypatch.setattr(settings, "TAILSCALE_ENABLED", False)
    with pytest.raises(NetworkTargetUnavailable):
        await request_target(env.ctx, env.target.id, method="GET", path="/api")
    assert env.audits[0]["details"]["result"] == "refused"

    monkeypatch.setattr(settings, "TAILSCALE_ENABLED", True)
    monkeypatch.setattr(http_target.NetworkTargetClient, "available", lambda self: False)
    client = _client(env)
    assert client.connection_id is None
    with pytest.raises(NetworkTargetUnavailable):
        await client.open()
    await client.close()


async def test_open_spawn_failure_and_unexpected_error_close_the_session(env, monkeypatch):
    from app.services.network_connections.broker import BrokerFailure

    monkeypatch.setattr(
        http_target.NetworkTargetClient,
        "spawn",
        AsyncMock(side_effect=BrokerFailure("runtime_unavailable")),
    )
    with pytest.raises(NetworkTargetUnavailable):
        await _client(env).open()

    monkeypatch.setattr(
        http_target.NetworkTargetClient,
        "spawn",
        AsyncMock(side_effect=RuntimeError("spawn exploded")),
    )
    with pytest.raises(RuntimeError, match="spawn exploded"):
        await _client(env).open()


async def test_open_times_out_waiting_for_the_child_to_be_ready(env, monkeypatch):
    monkeypatch.setattr(http_target, "CONNECT_SECONDS", 0.05)
    env.start(_frames([]))
    with pytest.raises(NetworkTargetUnavailable):
        await _client(env).open()


async def test_a_pinned_shape_change_mid_session_is_refused(env, monkeypatch):
    changed = SimpleNamespace(**{**vars(env.target), "port": 9443})
    monkeypatch.setattr(
        http_target,
        "authorize_target_use",
        AsyncMock(
            side_effect=[
                AuthorizedNetworkTarget(target=env.target, connection=env.row),
                AuthorizedNetworkTarget(target=changed, connection=env.row),
            ]
        ),
    )
    env.start(_answer())
    with pytest.raises(AuthorizationError, match="not available"):
        await _client(env).open()


@pytest.mark.parametrize(
    "arrange",
    ["missing_row", "no_state", "already_running", "lease_refused"],
)
async def test_claim_refusals_never_spawn_the_child(env, monkeypatch, arrange):
    spawn = AsyncMock()
    monkeypatch.setattr(http_target.NetworkTargetClient, "spawn", spawn)
    if arrange == "missing_row":
        monkeypatch.setattr(network_connection_repo, "get_by_id", AsyncMock(return_value=None))
    elif arrange == "no_state":
        env.row.state_payload = None
    elif arrange == "already_running":
        env.row.runtime_state = "running"
    else:
        monkeypatch.setattr(network_connection_repo, "claim_lease", AsyncMock(return_value=None))
    with pytest.raises(NetworkTargetUnavailable):
        await _client(env).open()
    spawn.assert_not_awaited()


async def test_request_before_open_and_beyond_the_limits_is_refused(env):
    client = _client(env)
    with pytest.raises(NetworkTargetUnavailable):
        await client.request(method="GET", path="/api")
    await client.close()

    client, node = await _opened(env)
    try:
        assert client.connection_id == env.row.id
        for kwargs in (
            {"body": b"x" * (http_target.MAX_REQUEST_BODY_BYTES + 1)},
            {"max_bytes": 0},
            {"max_bytes": http_target.MAX_RESPONSE_BYTES + 1},
            {"headers": {f"X-H-{index}": "v" for index in range(33)}},
        ):
            with pytest.raises(BadRequestError):
                await client.request(method="POST", path="/api", **kwargs)
        assert not any(frame["type"] == "http_request" for frame in node.sent)
    finally:
        await client.close()
    # Closing twice, and closing a session that never opened, are both quiet.
    await client.close()


async def test_renewal_refuses_when_disabled_or_the_lease_is_lost(env, monkeypatch):
    client, _node = await _opened(env)
    try:
        monkeypatch.setattr(settings, "TAILSCALE_ENABLED", False)
        with pytest.raises(NetworkTargetUnavailable):
            await client.request(method="GET", path="/api")
        monkeypatch.setattr(settings, "TAILSCALE_ENABLED", True)

        monkeypatch.setattr(network_connection_repo, "renew_lease", AsyncMock(return_value=False))
        with pytest.raises(NetworkTargetUnavailable):
            await client.request(method="GET", path="/api")

        renew = AsyncMock(return_value=True)
        monkeypatch.setattr(network_connection_repo, "renew_lease", renew)
        client._generation = None
        with pytest.raises(NetworkTargetUnavailable):
            await client.request(method="GET", path="/api")
        renew.assert_not_awaited()
    finally:
        await client.close()


async def test_a_broken_child_pipe_fails_the_request_and_sticks(env):
    client, node = await _opened(env)
    try:

        def broken(_data):
            raise BrokenPipeError

        node.write = broken
        with pytest.raises(NetworkTargetUnavailable):
            await client.request(method="GET", path="/api")
        assert client._failure is not None
        # The failure is cached: a second request refuses without sending.
        with pytest.raises(NetworkTargetUnavailable):
            await client.request(method="GET", path="/api")
    finally:
        await client.close()


async def test_a_request_the_child_never_answers_times_out(env, monkeypatch):
    monkeypatch.setattr(http_target, "REQUEST_SECONDS", 0.05)
    client, _node = await _opened(env, _frames([{"type": "http_ready"}], []))
    try:
        with pytest.raises(NetworkTargetUnavailable):
            await client.request(method="GET", path="/api")
        assert client._failure is not None
    finally:
        await client.close()


@pytest.mark.parametrize(
    "request_frames,kills_session",
    [
        # Done with no status line ever arriving.
        ([{"type": "done", "id": "request", "truncated": False}], False),
        # A second status line for one request.
        (
            [
                {"type": "http_response", "id": "request", "status": 200, "headers": {}},
                {"type": "http_response", "id": "request", "status": 200, "headers": {}},
            ],
            True,
        ),
        # An answer naming a request nobody made.
        ([{"type": "done", "id": 999, "truncated": False}], True),
        # Body bytes that are not base64.
        (
            [
                {"type": "http_response", "id": "request", "status": 200, "headers": {}},
                {"type": "data", "id": "request", "data": "not base64!"},
            ],
            True,
        ),
        # Body bytes before any status line.
        ([{"type": "data", "id": "request", "data": base64.b64encode(b"x").decode()}], True),
    ],
)
async def test_malformed_answers_fail_closed(env, request_frames, kills_session):
    client, _node = await _opened(env, _frames([{"type": "http_ready"}], request_frames))
    try:
        with pytest.raises(NetworkTargetUnavailable):
            await client.request(method="GET", path="/api")
        if kills_session:
            await _wait_failure(client)
    finally:
        await client.close()


async def test_an_answer_larger_than_the_cap_fails_closed(env):
    client, _node = await _opened(env, _answer(body=b"hello"))
    try:
        with pytest.raises(NetworkTargetUnavailable):
            await client.request(method="GET", path="/api", max_bytes=2)
    finally:
        await client.close()


@pytest.mark.parametrize(
    "start_frames",
    [
        [{"type": "status", "backend_state": "Running", "key_expired": True}],
        [{"type": "status", "backend_state": "NeedsLogin"}],
        [{"type": "status", "backend_state": "NeedsMachineAuth"}],
        [{"type": "error", "code": "runtime_failed"}],
        [{"type": "complete", "reason": "logged_out"}],
        [{"type": "bogus"}],
    ],
)
async def test_a_child_that_never_becomes_ready_refuses_the_open(env, start_frames):
    env.start(_frames(start_frames))
    with pytest.raises(NetworkTargetUnavailable):
        await _client(env).open()


async def test_a_second_ready_frame_kills_the_session(env):
    client, node = await _opened(env, _frames([{"type": "http_ready"}, {"type": "http_ready"}]))
    try:
        await _wait_failure(client)
        with pytest.raises(NetworkTargetUnavailable):
            await client.request(method="GET", path="/api")
        assert not any(frame["type"] == "http_request" for frame in node.sent)
    finally:
        await client.close()


async def test_the_child_disconnecting_kills_the_session(env):
    client, node = await _opened(env)
    try:
        node.stdout.feed_eof()
        await _wait_failure(client)
        with pytest.raises(NetworkTargetUnavailable):
            await client.request(method="GET", path="/api")
    finally:
        await client.close()


def _fake_process(lines):
    return SimpleNamespace(stdout=SimpleNamespace(readline=AsyncMock(side_effect=lines)))


async def test_receive_tolerates_a_quiet_child_then_refuses_bad_frames(env):
    from app.services.network_connections.broker import BrokerFailure

    client, _node = await _opened(env)
    try:
        # A readline timeout is just a quiet child; the next line decides.
        with pytest.raises(BrokerFailure):
            await client._receive_http(_fake_process([TimeoutError(), b""]))
        # An oversized frame is a disconnect, never a truncated parse.
        with pytest.raises(BrokerFailure):
            await client._receive_http(_fake_process([b"x" * (http_target.MAX_FRAME_BYTES + 1)]))
        # A frame that does not validate is refused, contents unkept.
        with pytest.raises(BrokerFailure):
            await client._receive_http(_fake_process([b"not json\n"]))
        # No stdout at all is a runtime that cannot answer.
        with pytest.raises(BrokerFailure):
            await client._receive_http(SimpleNamespace(stdout=None))
        # A ready frame with nobody waiting is out of sequence.
        ready = client._ready
        client._ready = None
        try:
            with pytest.raises(BrokerFailure):
                await client._receive_http(_fake_process([b'{"type":"http_ready"}\n']))
        finally:
            client._ready = ready
    finally:
        await client.close()


async def test_receive_refuses_a_status_for_another_node(env):
    client, _node = await _opened(env)
    try:
        client._node_id = "node-1"
        status = (
            json.dumps({"type": "status", "backend_state": "Running", "node_id": "node-2"}).encode()
            + b"\n"
        )
        with pytest.raises(NetworkTargetUnavailable):
            await client._receive_http(_fake_process([status]))
        # The pinned node reporting in is fine; the disconnect after it is not.
        from app.services.network_connections.broker import BrokerFailure

        status = (
            json.dumps({"type": "status", "backend_state": "Running", "node_id": "node-1"}).encode()
            + b"\n"
        )
        with pytest.raises(BrokerFailure):
            await client._receive_http(_fake_process([status, b""]))
    finally:
        await client.close()


async def test_state_frames_persist_before_they_are_acked(env):
    from app.services.network_connections.broker import BrokerFailure

    client, node = await _opened(env)
    try:
        state = (
            json.dumps({"type": "state", "sequence": 1, "state": {"_machinekey": "bmV3"}}).encode()
            + b"\n"
        )
        with pytest.raises(BrokerFailure):
            await client._receive_http(_fake_process([state, b""]))
        assert client._sequence == 1
        assert {"type": "ack", "sequence": 1} in node.sent
        update = network_connection_repo.update
        changes = update.await_args.kwargs["changes"]
        assert changes["state_sequence"] == env.row.state_sequence + 1
        assert "bmV3" not in changes["state_payload"]

        # A replayed or skipped sequence is refused and never acked.
        node.sent.clear()
        replay = (
            json.dumps({"type": "state", "sequence": 1, "state": {"_machinekey": "bmV3"}}).encode()
            + b"\n"
        )
        with pytest.raises(BrokerFailure):
            await client._receive_http(_fake_process([replay]))
        assert not any(frame["type"] == "ack" for frame in node.sent)
    finally:
        await client.close()


async def test_persist_refuses_when_the_lease_or_row_is_gone(env, monkeypatch):
    from app.services.network_connections.broker import BrokerFailure
    from app.services.network_connections.protocol import StateFrame

    client, _node = await _opened(env)
    frame = StateFrame(type="state", sequence=1, state={"_machinekey": "bmV3"})
    try:
        monkeypatch.setattr(network_connection_repo, "get_by_id", AsyncMock(return_value=None))
        with pytest.raises(BrokerFailure):
            await client._persist(frame)

        monkeypatch.setattr(network_connection_repo, "get_by_id", AsyncMock(return_value=env.row))
        generation = client._generation
        client._generation = None
        with pytest.raises(BrokerFailure):
            await client._persist(frame)
        client._generation = generation

        monkeypatch.setattr(network_connection_repo, "update", AsyncMock(return_value=None))
        with pytest.raises(BrokerFailure):
            await client._persist(frame)
    finally:
        await client.close()


async def test_send_without_a_child_is_a_broker_failure(env):
    from app.services.network_connections.broker import BrokerFailure

    client = _client(env)
    with pytest.raises(BrokerFailure):
        await client._send({"type": "heartbeat"})
    client._process = SimpleNamespace(stdin=None)
    with pytest.raises(BrokerFailure):
        await client._send({"type": "heartbeat"})
    client._process = None
    await client.close()


async def test_fail_leaves_settled_futures_alone(env):
    client = _client(env)
    loop = asyncio.get_running_loop()
    ready = loop.create_future()
    ready.set_result(None)
    pending_done = loop.create_future()
    pending_done.set_result(False)
    client._ready = ready
    client._pending = http_target._Pending(id=1, done=pending_done, max_bytes=10)
    failure = NetworkTargetUnavailable()
    client._fail(failure)
    assert client._failure is failure
    assert ready.result() is None and pending_done.result() is False
    client._pending = None
    await client.close()


def test_path_and_header_edges():
    assert path_problem("/api", "/api/") is None
    assert path_problem("/anything", "/") is None
    for raw in (
        "/" + "a" * http_target.MAX_PATH_BYTES,
        "/api/items#fragment",
        "/api/it\x01ems",
        "/api/it\x7fems",
        "/api/%5csecret",
        "/api/./items",
    ):
        assert path_problem(raw, "/api") is not None, raw
    assert headers_problem({"X-Test": "a\tb"}) is None
    assert headers_problem({f"X-H-{index}": "v" for index in range(33)}) == "Too many headers"
    for headers in (
        {"X-Test": "v" * (http_target.MAX_HEADER_VALUE_BYTES + 1)},
        {"X-Test": "a\x7fb"},
        {"": "v"},
        {"Proxy-Authorization": "Basic x"},
        {"Upgrade": "websocket"},
    ):
        assert headers_problem(headers) is not None, headers
