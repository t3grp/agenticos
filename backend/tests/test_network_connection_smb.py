"""The share session fails closed and never trusts the node process; no test uses a network."""

import asyncio
import base64
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import SecretStr

from app.core.config import settings
from app.core.vault import seal, unseal
from app.repositories import network_connection_repo
from app.services.network_connections import authority, smb
from app.services.network_connections.broker import BrokerFailure
from app.services.network_connections.protocol import SmbDoneFrame, StateFrame
from app.services.network_connections.secrets import connection_scope
from tests.network_connection_fixtures import network_row

pytestmark = [pytest.mark.anyio, pytest.mark.security]

PASSWORD = "synthetic-password"


def share_row(**changes):
    row = network_row(
        **{
            "scope": "org",
            "visibility": "org",
            "desired_state": "active",
            "auth_state": "authenticated",
            "peers": [{"id": "peer-1"}],
            **changes,
        }
    )
    sealed = seal(
        json.dumps({"state": {"_machinekey": "a2V5"}}),
        scope=connection_scope(row),
        key_version=1,
    )
    row.state_payload = sealed.ciphertext
    row.secret_key_version = sealed.key_version
    return row


class FakeNode:
    """Stands in for the child: records what it was sent and answers by script."""

    def __init__(self, answer) -> None:
        self.stdout = asyncio.StreamReader()
        self.stdin = self
        self.sent: list[dict] = []
        self.answer = answer

    def write(self, data: bytes) -> None:
        frame = json.loads(data)
        self.sent.append(frame)
        for reply in self.answer(frame):
            if reply is None:
                self.stdout.feed_eof()
            elif isinstance(reply, bytes):
                self.stdout.feed_data(reply)
            else:
                self.stdout.feed_data(json.dumps(reply).encode() + b"\n")

    async def drain(self) -> None:
        return None


def data(request_id: int, content: bytes) -> dict:
    return {"type": "data", "id": request_id, "data": base64.b64encode(content).decode()}


def done(request_id: int, truncated: bool = False) -> dict:
    return {"type": "done", "id": request_id, "truncated": truncated}


def scripted(*replies):
    """Answer `start` with ready, and each request with the next scripted replies."""
    queue = list(replies)

    def answer(frame):
        if frame["type"] == "start":
            return [{"type": "smb_ready"}]
        if frame["type"] in ("list", "read"):
            return queue.pop(0)
        return []

    return answer


@pytest.fixture
def env(monkeypatch):
    row = share_row()

    @asynccontextmanager
    async def transaction():
        yield MagicMock()

    monkeypatch.setattr(smb, "get_worker_db_context", transaction)
    monkeypatch.setattr(settings, "TAILSCALE_ENABLED", True)
    org = SimpleNamespace(tailscale_enabled=True)
    monkeypatch.setattr(authority.organization_repo, "get_by_id", AsyncMock(return_value=org))
    repo = SimpleNamespace(
        get_by_id=AsyncMock(return_value=row),
        claim_lease=AsyncMock(return_value=row),
        renew_lease=AsyncMock(return_value=True),
        release_lease=AsyncMock(return_value=True),
        update=AsyncMock(return_value=row),
    )
    for name, mock in vars(repo).items():
        monkeypatch.setattr(network_connection_repo, name, mock)
    monkeypatch.setattr(smb.SmbShare, "available", lambda self: True)
    stop = AsyncMock()
    monkeypatch.setattr(smb.SmbShare, "_stop", stop)

    def start(answer) -> tuple[smb.SmbShare, FakeNode]:
        node = FakeNode(answer)
        monkeypatch.setattr(smb.SmbShare, "spawn", AsyncMock(return_value=node))
        share = smb.SmbShare(
            organization_id=row.organization_id,
            connection_id=row.id,
            target=smb.SmbTarget(
                peer_id="peer-1",
                share="team",
                username="reader",
                password=SecretStr(PASSWORD),
                domain="",
            ),
        )
        return share, node

    return SimpleNamespace(row=row, repo=repo, stop=stop, start=start, org=org)


async def test_a_session_lists_reads_and_releases_its_lease(env):
    entry = {"name": "Zażółć 文件.txt", "dir": False, "reparse": False, "size": 5, "modified_ns": 7}
    share, node = env.start(
        scripted(
            [{"type": "entries", "id": 1, "entries": [entry]}, done(1, truncated=True)],
            [data(2, b"he"), data(2, b"llo"), done(2)],
        )
    )
    await share.open()
    entries, truncated = await share.list("")
    received = bytearray()
    await share.read("Zażółć 文件.txt", max_bytes=5, sink=received.extend)
    await share.close()
    await share.close()

    assert [e.name for e in entries] == ["Zażółć 文件.txt"]
    assert truncated
    assert bytes(received) == b"hello"
    start = node.sent[0]
    assert start["mode"] == "smb"
    assert start["smb"]["peer_id"] == "peer-1"
    assert {frame["type"] for frame in node.sent} == {"start", "heartbeat", "list", "read"}
    env.repo.release_lease.assert_awaited_once()
    env.stop.assert_awaited_once()
    assert PASSWORD not in repr(share.target)


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"scope": "user"}, "does not exist"),
        ({"desired_state": "paused"}, "paused"),
        ({"desired_state": "revoked"}, "revoked"),
        ({"auth_state": "expired"}, "not signed in"),
        ({"peers": [{"id": "another"}]}, "selected device"),
    ],
)
async def test_an_unusable_connection_is_refused_before_any_process(env, changes, message):
    env.repo.get_by_id.return_value = share_row(**changes)
    share, node = env.start(scripted())

    with pytest.raises(smb.ShareUnavailableError, match=message):
        await share.open()

    assert node.sent == []
    env.repo.claim_lease.assert_not_awaited()


async def test_a_missing_connection_is_refused(env):
    env.repo.get_by_id.return_value = None
    share, node = env.start(scripted())

    with pytest.raises(smb.ShareUnavailableError, match="does not exist"):
        await share.open()

    assert node.sent == []


async def test_a_disabled_deployment_is_refused(env, monkeypatch):
    monkeypatch.setattr(settings, "TAILSCALE_ENABLED", False)
    share, _ = env.start(scripted())

    with pytest.raises(smb.ShareUnavailableError, match="not enabled"):
        await share.open()


async def test_an_org_that_is_off_is_refused_before_any_process(env):
    env.org.tailscale_enabled = False
    share, node = env.start(scripted())

    with pytest.raises(smb.ShareUnavailableError, match="not enabled for this organization"):
        await share.open()

    assert node.sent == []
    env.repo.claim_lease.assert_not_awaited()


async def test_turning_the_org_off_is_rejected_on_renewal_even_with_an_open_lease(env):
    share, _ = env.start(scripted())
    await share.open()
    env.org.tailscale_enabled = False

    with pytest.raises(smb.ShareUnavailableError, match="not enabled for this organization"):
        await share._renew()
    await share.close()


async def test_a_source_authorizer_runs_before_claim_and_each_renewal(env):
    authorize = AsyncMock()
    share, _ = env.start(scripted())
    share._authorize = authorize

    await share.open()
    before = authorize.await_count
    assert before >= 2  # admission and renewal before ready
    await share._renew()
    assert authorize.await_count == before + 1
    await share.close()


async def test_a_disabled_worker_is_rejected_on_renewal_even_with_an_open_lease(env, monkeypatch):
    share, _ = env.start(scripted())
    await share.open()
    monkeypatch.setattr(settings, "TAILSCALE_ENABLED", False)

    with pytest.raises(smb.ShareUnavailableError, match="disabled"):
        await share._renew()
    await share.close()


async def test_a_failed_session_cannot_authorize_downstream_writes(env):
    share, _ = env.start(scripted())
    share._failure = smb.ShareUnavailableError(message="revoked")
    with pytest.raises(smb.ShareUnavailableError, match="revoked"):
        await share.check_authority()
    env.repo.renew_lease.assert_not_awaited()


@pytest.mark.parametrize("runtime_state, claimed", [("running", True), ("stopped", False)])
async def test_a_connection_held_by_another_task_is_busy(env, runtime_state, claimed):
    env.repo.get_by_id.return_value = share_row(runtime_state=runtime_state)
    if not claimed:
        env.repo.claim_lease.return_value = None
    share, node = env.start(scripted())

    with pytest.raises(smb.ShareUnavailableError, match="busy"):
        await share.open()

    assert node.sent == []


@pytest.mark.parametrize(
    "reply, message",
    [
        ({"type": "error", "code": "peer_unavailable"}, "not available"),
        ({"type": "error", "code": "smb_refused"}, "refused the sign-in"),
        ({"type": "error", "code": "smb_multiple_shares"}, "dedicated account"),
        ({"type": "error", "code": "smb_share_boundary_unverified"}, "browseable shares"),
        ({"type": "error", "code": "smb_writable_account"}, "write access"),
        ({"type": "error", "code": "smb_write_check_failed"}, "did not confirm write denial"),
        ({"type": "error", "code": "something_new"}, "could not be read"),
        ({"type": "complete", "reason": "stopped"}, "could not be read"),
        ({"type": "unknown"}, "could not be read"),
        (None, "could not be read"),
    ],
)
async def test_a_node_that_never_becomes_ready_fails_and_releases(env, reply, message):
    share, _ = env.start(lambda frame: [reply] if frame["type"] == "start" else [])

    with pytest.raises(smb.ShareUnavailableError, match=message):
        await share.open()

    env.repo.release_lease.assert_awaited_once()


async def test_a_node_that_needs_a_new_sign_in_fails(env):
    status = {
        "type": "status",
        "backend_state": "NeedsLogin",
        "tailnet_name": None,
        "node_id": None,
        "peers": [],
        "key_expired": False,
    }
    share, _ = env.start(lambda frame: [status] if frame["type"] == "start" else [])

    with pytest.raises(smb.ShareUnavailableError, match="not signed in"):
        await share.open()


async def test_a_revocation_during_the_session_fails_the_next_request(env):
    env.repo.renew_lease.side_effect = [True, True, False]
    share, node = env.start(scripted([done(1)]))
    await share.open()
    env.repo.renew_lease.side_effect = None
    env.repo.renew_lease.return_value = False
    env.row.desired_state = "revoked"

    async with asyncio.timeout(10):
        await share._pump
    with pytest.raises(smb.ShareUnavailableError, match="revoked"):
        await share.list("")
    await share.close()

    assert not [frame for frame in node.sent if frame["type"] == "list"]


async def test_a_lease_lost_to_a_policy_change_stops_the_session(env):
    env.repo.renew_lease.return_value = False
    share, _ = env.start(scripted())

    with pytest.raises(smb.ShareUnavailableError, match="changed"):
        await share.open()


async def test_one_refused_file_leaves_the_session_usable(env):
    share, _ = env.start(
        scripted(
            [{"type": "failed", "id": 1, "code": "not_found"}],
            [done(2)],
        )
    )
    await share.open()

    with pytest.raises(smb.ShareEntryError) as refused:
        await share.read("gone.txt", max_bytes=5, sink=bytearray().extend)
    assert await share.list("") == ([], False)
    await share.close()

    assert refused.value.reason == "not_found"


async def test_a_refusal_by_the_receiver_waits_for_the_node_to_finish(env):
    def refuse(_chunk):
        raise ValueError("over the sync budget")

    share, _ = env.start(scripted([data(1, b"a"), data(1, b"b"), done(1)], [done(2)]))
    await share.open()

    with pytest.raises(ValueError, match="budget"):
        await share.read("big.bin", max_bytes=5, sink=refuse)
    assert await share.list("") == ([], False)
    await share.close()


@pytest.mark.parametrize(
    "request_name, replies",
    [
        ("read", [data(1, b"too long")]),
        ("read", [{"type": "data", "id": 1, "data": "!!!"}]),
        ("list", [data(1, b"a")]),
        ("list", [done(9)]),
        ("list", [{"type": "smb_ready"}]),
        ("list", [b"x" * 10 + b"\n"]),
    ],
)
async def test_an_answer_the_request_did_not_ask_for_ends_the_session(env, request_name, replies):
    share, _ = env.start(scripted(replies))
    await share.open()
    call = (
        share.read("a", max_bytes=3, sink=bytearray().extend)
        if request_name == "read"
        else share.list("")
    )

    with pytest.raises(smb.ShareUnavailableError):
        await call
    with pytest.raises(smb.ShareUnavailableError):
        await share.list("")
    await share.close()


async def test_a_directory_larger_than_the_limit_is_not_accepted(env, monkeypatch):
    monkeypatch.setattr(smb, "MAX_DIRECTORY_ENTRIES", 1)
    entry = {"name": "a", "dir": False, "reparse": False, "size": 0, "modified_ns": 0}
    share, _ = env.start(scripted([{"type": "entries", "id": 1, "entries": [entry, entry]}]))
    await share.open()

    with pytest.raises(smb.ShareUnavailableError):
        await share.list("")
    await share.close()


async def test_a_node_that_stops_answering_times_out(env, monkeypatch):
    monkeypatch.setattr(smb, "REQUEST_SECONDS", 0.05)
    share, _ = env.start(scripted([]))
    await share.open()

    with pytest.raises(smb.ShareUnavailableError):
        await share.list("")
    await share.close()


async def test_a_node_that_never_starts_times_out(env, monkeypatch):
    monkeypatch.setattr(smb, "CONNECT_SECONDS", 0.05)
    share, _ = env.start(lambda _frame: [])

    with pytest.raises(smb.ShareUnavailableError):
        await share.open()

    env.repo.release_lease.assert_awaited_once()


async def test_a_cancelled_open_still_releases_the_lease(env):
    share, _ = env.start(lambda _frame: [])
    task = asyncio.create_task(share.open())
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    env.repo.release_lease.assert_awaited_once()


async def test_new_node_state_is_sealed_before_it_is_acknowledged(env):
    state = {"type": "state", "sequence": 1, "state": {"_machinekey": "bmV3"}}

    def answer(frame):
        if frame["type"] == "start":
            return [state]
        return [{"type": "smb_ready"}] if frame["type"] == "ack" else []

    share, node = env.start(answer)
    await share.open()
    await share.close()

    changes = env.repo.update.await_args.kwargs["changes"]
    saved = unseal(
        changes["state_payload"],
        scope=connection_scope(env.row),
        key_version=changes["secret_key_version"],
    )
    assert json.loads(saved) == {"state": {"_machinekey": "bmV3"}}
    assert {"type": "ack", "sequence": 1} in node.sent


@pytest.mark.parametrize("sequence, updated", [(2, True), (1, False)])
async def test_node_state_out_of_order_or_without_the_lease_is_refused(env, sequence, updated):
    if not updated:
        env.repo.update.return_value = None
    state = {"type": "state", "sequence": sequence, "state": {"_machinekey": "bmV3"}}
    share, node = env.start(lambda frame: [state] if frame["type"] == "start" else [])

    with pytest.raises(smb.ShareUnavailableError):
        await share.open()

    assert not [frame for frame in node.sent if frame["type"] == "ack"]


async def test_node_state_is_not_saved_without_a_claimed_lease(env):
    share, _ = env.start(scripted())
    frame = StateFrame(type="state", sequence=1, state={"_machinekey": SecretStr("a2V5")})

    with pytest.raises(BrokerFailure):
        await share._persist(frame)
    with pytest.raises(BrokerFailure):
        await share._send({"type": "heartbeat"})
    with pytest.raises(BrokerFailure):
        await share._receive_share(SimpleNamespace(stdout=None))
    with pytest.raises(BrokerFailure):
        share._answer(SmbDoneFrame(type="done", id=1, truncated=False))


@pytest.mark.parametrize("node_id, accepted", [("node-1", True), ("node-2", False)])
async def test_a_status_from_another_device_identity_fails_closed(env, node_id, accepted):
    env.repo.get_by_id.return_value = share_row(node_id="node-1")
    status = {
        "type": "status",
        "backend_state": "Running",
        "tailnet_name": None,
        "node_id": node_id,
        "peers": [],
        "key_expired": False,
    }
    share, _ = env.start(
        lambda frame: [status, {"type": "smb_ready"}] if frame["type"] == "start" else []
    )

    if accepted:
        await share.open()
        await share.close()
    else:
        with pytest.raises(smb.ShareUnavailableError, match="enrolled device"):
            await share.open()
