"""One synthetic PostgreSQL unlink across a suspended exclusive bridge owner."""

import asyncio
import os
import socket
import sys
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.exceptions import AuthorizationError
from app.core.permissions import AuthContext
from app.repositories import whatsapp_personal_cleanup as cleanup_repo
from app.repositories import whatsapp_personal_provisioning
from app.services.whatsapp_personal_bridge import WhatsAppPersonalBridgeService
from app.services.whatsapp_personal_linking import (
    WhatsAppPersonalCleanupService,
    WhatsAppPersonalLinkingService,
)
from app.worker.jobs import StartWhatsAppPersonal
from tests.integration.proxy_task_ownership import (
    ResponseObservation,
    RouteFirstSend,
    accept_boot_refusal,
    close_writers_preserving_error,
    framing_kind,
    pump_both,
    read_http_message,
    response_has_explicit_boundary,
)
from tests.integration.whatsapp_signed_harness import SignedMtlsHarness
from tests.integration.workflow_run_support import seed_member

pytestmark = [pytest.mark.anyio, pytest.mark.security]


def _record_cleanup_error(failures, label, error):
    error.add_note(f"synthetic cleanup step: {label}")
    failures.append(error)


def _raise_cleanup_errors(failures, original):
    if failures:
        errors = [original, *failures] if original is not None else failures
        raise BaseExceptionGroup("synthetic cleanup failed", errors) from None


async def _child_diagnostics(process) -> str:
    """Read a bounded synthetic-child error without waiting for a live process to exit."""
    stderr = b""
    if process.stderr is not None:
        with suppress(TimeoutError):
            stderr = await asyncio.wait_for(process.stderr.read(4096), 0.25)
    detail = stderr.decode(errors="replace").replace(
        "synthetic-test-secret-0123456789-abcdef", "[redacted]"
    )
    return f"child returncode={process.returncode}; stderr={detail!r}"


async def _child_ready(process) -> bytes:
    assert process.stdout is not None
    try:
        line = await asyncio.wait_for(process.stdout.readline(), 10)
    except TimeoutError as error:
        raise AssertionError(
            f"child readiness timed out; {await _child_diagnostics(process)}"
        ) from error
    if not line.startswith(b"ready:"):
        raise AssertionError(
            f"invalid child readiness {line!r}; {await _child_diagnostics(process)}"
        )
    return line


@pytest.mark.skipif(
    not os.environ.get("WHATSAPP_COMBINED_LOCK") or not os.environ.get("WHATSAPP_COMBINED_NODE"),
    reason="requires the isolated protected synthetic ownership fixture",
)
async def test_paused_owned_start_unlink_closure_death_restart(
    db: AsyncSession, engine: AsyncEngine, monkeypatch
):
    import app.services.whatsapp_personal_linking as linking

    lock = os.environ["WHATSAPP_COMBINED_LOCK"]
    node = os.environ["WHATSAPP_COMBINED_NODE"]
    bridge_dir = Path(lock).parent
    assert bridge_dir == Path("/bridge-ownership-proof")
    secret = "synthetic-test-secret-0123456789-abcdef"
    owner, org = await seed_member(db)
    org.whatsapp_personal_enabled = True
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.auth_state_encrypted = "synthetic-recovery-snapshot"
    job = StartWhatsAppPersonal(
        account_id=account.id, organization_id=org.id, generation=account.authorization_generation
    )
    ctx = AuthContext(user_id=owner.id, organization_id=org.id, role="owner")
    await db.commit()
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def worker_db():
        async with factory() as session, session.begin():
            yield session

    harness = SignedMtlsHarness(monkeypatch, factory, secret)
    await harness.start_backend()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    await harness.start_bridge_proxy(port)
    origin = f"https://127.0.0.1:{harness.bridge_port}"
    processes = []
    harness.children = processes
    node_pids = []

    async def launch(*, pause: bool, script: str = "synthetic_owned_start.ts"):
        harness.phase = "launch"
        args = [
            "sudo",
            "-n",
            "-u",
            "nobody",
            "env",
            f"WHATSAPP_BRIDGE_LOCK_PATH={lock}",
            f"WHATSAPP_BRIDGE_JOURNAL_PATH={lock}.journal",
            f"WHATSAPP_BRIDGE_SHARED_SECRET={secret}",
            "ENVIRONMENT=staging",
            "WHATSAPP_PERSONAL_STAGING_ACTIVATION=true",
            *harness.node_environment(),
            f"WHATSAPP_BRIDGE_PORT={port}",
            f"WHATSAPP_TEST_PAUSE_FACTORY={int(pause)}",
            "/usr/bin/python3",
            "process_ownership.py",
            "exec",
            node,
            "--import",
            "./quiet.ts",
            script,
        ]
        process = await asyncio.create_subprocess_exec(
            *args,
            cwd=str(bridge_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        processes.append(process)
        return process

    async def ready(process):
        line = await _child_ready(process)
        pid = int(line.removeprefix(b"ready:"))
        node_pids.append(pid)
        return pid

    async def bounded_helper(*args):
        helper = await asyncio.create_subprocess_exec(*args)
        try:
            return await asyncio.wait_for(helper.wait(), 5)
        except TimeoutError:
            helper.kill()
            await asyncio.wait_for(helper.wait(), 5)
            raise

    async def signal(pid, name):
        if Path(f"/proc/{pid}").exists():
            assert await bounded_helper("sudo", "-n", "kill", f"-{name}", str(pid)) == 0

    async def kill_group(process):
        harness.phase = "intentional-child-kill"
        await bounded_helper("sudo", "-n", "kill", "-KILL", "--", f"-{process.pid}")
        await asyncio.wait_for(process.wait(), 10)

    async def wait_stopped(pid):
        for _ in range(100):
            status = Path(f"/proc/{pid}/status").read_text()
            if "State:\tT" in status:
                return
            await asyncio.sleep(0.05)
        pytest.fail("synthetic owner did not enter SIGSTOP")

    monkeypatch.setattr(linking, "_worker_db_context", worker_db)
    monkeypatch.setattr(linking, "available_for_start", lambda: True)
    monkeypatch.setattr(linking.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    boot_id = None

    async def start_on_real_owner(_self, account_id, generation):
        nonlocal boot_id
        async with harness.client(timeout=20.0) as client:
            boot_id = (await client.get(f"{origin}/internal/v1/boot")).json()["boot_id"]
            response = await client.post(
                f"{origin}/internal/v1/accounts/{account_id}/start",
                json={"generation": str(generation), "boot_id": boot_id, "allowed_chats": []},
            )
            assert response.status_code == 200

    monkeypatch.setattr(linking.WhatsAppPersonalBridgeClient, "start", start_on_real_owner)
    task = None
    try:
        # Exercise the actual production entrypoint through the same mTLS and
        # PostgreSQL verifier before running the synthetic socket race.
        baseline = await launch(pause=False, script="server.ts")
        harness.phase = "baseline-boot-poll"
        baseline_boot = None

        async def boot_probe(reader, writer, state):
            try:
                upstream_reader, upstream_writer = await asyncio.open_connection("127.0.0.1", port)
            except ConnectionRefusedError as error:
                accept_boot_refusal(state, "connect", error)
                return
            state["outcome"] = "forwarded"

            async def copy(source, destination):
                while data := await source.read(65536):
                    destination.write(data)
                    await destination.drain()
                destination.close()

            try:
                await pump_both(copy(reader, upstream_writer), copy(upstream_reader, writer))
            finally:
                await close_writers_preserving_error(upstream_writer)

        try:
            async with asyncio.timeout(10):
                while baseline_boot is None:
                    if baseline.returncode is not None:
                        raise AssertionError(
                            f"production entrypoint exited before registration; "
                            f"{await _child_diagnostics(baseline)}"
                        )
                    try:
                        probe_origin, probe = await harness.start_one_shot("boot-probe", boot_probe)
                        # The boot handler authorizes against the backend
                        # before replying, so a forwarded probe can take
                        # longer than a refused one; budget for that round
                        # trip instead of treating it as a refusal.
                        async with harness.client(timeout=2.0) as client:
                            response = await client.get(f"{probe_origin}/internal/v1/boot")
                            await client.aclose()
                            await harness.connections.drain()
                            assert (
                                probe["accepted"] == 1
                                and probe["identity"].operation == "boot-probe"
                            )
                            assert probe["outcome"] == "forwarded"
                            if response.status_code == 200:
                                baseline_boot = response.json()["boot_id"]
                            else:
                                await asyncio.sleep(0.05)
                    except httpx.HTTPError as error:
                        await harness.connections.drain()
                        assert (
                            probe["accepted"] == 1 and probe["identity"].operation == "boot-probe"
                        )
                        if probe["outcome"] == "forwarded":
                            # Listening but not yet answering within the
                            # probe budget (the authorize-control round
                            # trip under load): retry with a fresh signed
                            # request, as for a non-200 reply. Any other
                            # forwarded failure is a real defect.
                            assert isinstance(error, httpx.TimeoutException)
                            await asyncio.sleep(0.05)
                            continue
                        assert probe["outcome"] == "refused"
                        identity, stage, error = probe["expected_error"]
                        assert identity == probe["identity"] and stage == "connect"
                        assert isinstance(error, ConnectionRefusedError)
                        await asyncio.sleep(0.05)
        except TimeoutError as error:
            raise AssertionError(
                f"boot registration timed out; {await _child_diagnostics(baseline)}"
            ) from error
        from uuid import UUID

        from app.clients.whatsapp_personal_bridge import WhatsAppPersonalBridgeClient

        zero = UUID(int=0)
        replay_headers = WhatsAppPersonalBridgeClient._headers(
            "GET", "/internal/v1/boot", b"", zero, zero, zero
        )
        async with httpx.AsyncClient(verify=harness.client_context(), trust_env=False) as raw:
            assert (
                await raw.get(f"{origin}/internal/v1/boot", headers=replay_headers)
            ).status_code == 200
            assert (
                await raw.get(f"{origin}/internal/v1/boot", headers=replay_headers)
            ).status_code == 401
        assert await bounded_helper("sudo", "-n", "kill", "-STOP", "--", f"-{baseline.pid}") == 0
        harness.phase = "baseline-stopped"
        rival = await launch(pause=False)
        assert await asyncio.wait_for(rival.wait(), 10) != 0
        assert rival.stderr is not None
        assert b"Bridge ownership unavailable" in await rival.stderr.read()
        await harness.connections.drain()
        await kill_group(baseline)
        first = await launch(pause=True)
        first_pid = await ready(first)
        harness.phase = "owner-ready"
        task = asyncio.create_task(WhatsAppPersonalCleanupService().start(job))
        assert first.stdout is not None
        assert await asyncio.wait_for(first.stdout.readline(), 10) == b"factory-paused\n"
        assert boot_id != baseline_boot
        await wait_stopped(first_pid)
        assert not task.done()
        async with factory() as unlink_db, unlink_db.begin():
            accepted = await WhatsAppPersonalLinkingService(unlink_db).unlink(ctx)
            assert accepted.state == "unlink_pending"
        from app.repositories import whatsapp_cleanup_operation

        operation_id, epoch, cleanup_id = await harness.erase_lease(
            org.id, owner.id, job.account_id, job.generation
        )
        async with factory() as verify_db:
            cleanup = await cleanup_repo.owner_cleanup(
                verify_db, organization_id=org.id, user_id=owner.id
            )
            assert cleanup is not None and cleanup.status == "pending"
            with pytest.raises(AuthorizationError):
                await WhatsAppPersonalBridgeService(verify_db).auth_state(
                    job.account_id, job.generation, {}
                )
        second = await launch(pause=False)
        assert await asyncio.wait_for(second.wait(), 10) != 0
        assert second.stderr is not None
        assert b"Bridge ownership unavailable" in await second.stderr.read()
        async with harness.client(timeout=0.3) as client:
            with pytest.raises(httpx.TimeoutException):
                await client.post(
                    f"{origin}/internal/v1/accounts/{job.account_id}/stop",
                    json={
                        "generation": str(job.generation),
                        "boot_id": boot_id,
                        "logout": True,
                        "local_proof": True,
                        "operation_id": str(operation_id),
                        "owner_epoch": epoch,
                    },
                )
        async with factory() as verify_db:
            uncertain = await whatsapp_cleanup_operation.get(verify_db, operation_id=operation_id)
            retained = await cleanup_repo.cleanup_by_id(verify_db, cleanup_id=cleanup_id)
            assert uncertain is not None and uncertain.state == "pending"
            assert (
                retained is not None
                and retained.auth_state_encrypted == "synthetic-recovery-snapshot"
            )
        # DB unlink is pending: the already-admitted factory can still allocate.
        await signal(first_pid, "CONT")
        await asyncio.wait_for(task, 10)
        assert await asyncio.wait_for(first.stdout.readline(), 10) == b"socket-created\n"
        async with AsyncExitStack() as clients:
            client = await clients.enter_async_context(harness.client(timeout=10.0))
            proof = await client.post(
                f"{origin}/internal/v1/accounts/{job.account_id}/stop",
                json={
                    "generation": str(job.generation),
                    "boot_id": boot_id,
                    "logout": True,
                    "local_proof": True,
                    "operation_id": str(operation_id),
                    "owner_epoch": epoch,
                },
            )
            assert proof.status_code == 200
            assert proof.json() == {
                "account_id": str(job.account_id),
                "generation": str(job.generation),
                "boot_id": boot_id,
                "closure": "tracked_closed",
                "revocation": "fsynced",
            }
            assert await asyncio.wait_for(first.stdout.readline(), 10) == b"socket-closed\n"
            await client.aclose()
            await harness.connections.drain()
            await signal(first_pid, "KILL")
            await kill_group(first)
            node_pids.remove(first_pid)
            restarted = await launch(pause=False)
            restarted_pid = await ready(restarted)
            client = await clients.enter_async_context(harness.client(timeout=10.0))
            next_boot = (await client.get(f"{origin}/internal/v1/boot")).json()["boot_id"]
            assert next_boot != boot_id
            body = {"generation": str(job.generation), "allowed_chats": []}
            old = await client.post(
                f"{origin}/internal/v1/accounts/{job.account_id}/start",
                json={**body, "boot_id": boot_id},
            )
            revoked = await client.post(
                f"{origin}/internal/v1/accounts/{job.account_id}/start",
                json={**body, "boot_id": next_boot},
            )
            assert old.status_code == 409
            assert revoked.status_code in {401, 409}
            async with factory() as fresh_db, fresh_db.begin():
                fresh_owner, fresh_org = await seed_member(fresh_db)
                fresh_org.whatsapp_personal_enabled = True
                fresh_row = await whatsapp_personal_provisioning.create_pair(
                    fresh_db,
                    organization_id=fresh_org.id,
                    user_id=fresh_owner.id,
                    consent_version="synthetic-test-v1",
                    token_encrypted="synthetic-envelope",
                    secret_key_version=1,
                )
                fresh_account, fresh_generation = fresh_row.id, fresh_row.authorization_generation
            fresh = await client.post(
                f"{origin}/internal/v1/accounts/{fresh_account}/start",
                json={
                    "generation": str(fresh_generation),
                    "allowed_chats": [],
                    "boot_id": next_boot,
                },
            )
            assert fresh.status_code == 200
            assert restarted.stdout is not None
            assert await asyncio.wait_for(restarted.stdout.readline(), 10) == b"socket-created\n"
            # socket-created only proves the factory ran. The socket-open
            # handler then rechecks the generation (authorize-control),
            # persists auth state and posts the authenticated status, which
            # is what records self_jid. Wait for that terminal callback and
            # drain the proxy before killing the restarted child: killing it
            # mid-recheck leaves the backend response undeliverable, and
            # the harness drain then fails on the reset downstream.
            from sqlalchemy import select

            from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount

            async with asyncio.timeout(10):
                while True:
                    async with factory() as session:
                        status = (
                            await session.execute(
                                select(
                                    WhatsAppPersonalAccount.state,
                                    WhatsAppPersonalAccount.self_jid,
                                ).where(WhatsAppPersonalAccount.id == fresh_account)
                            )
                        ).one()
                    if status.self_jid is not None:
                        break
                    await asyncio.sleep(0.05)
            assert (status.state, status.self_jid) == ("authenticated", "1@s.whatsapp.net")
            await client.aclose()
            await harness.connections.drain()
            await signal(restarted_pid, "KILL")
            await kill_group(restarted)
            node_pids.remove(restarted_pid)
    finally:
        original = sys.exception()
        harness.phase = "cleanup"
        failures = []

        async def cleanup(label, action):
            try:
                await asyncio.wait_for(action, 15)
            except Exception as exc:
                _record_cleanup_error(failures, label, exc)

        for pid in node_pids:
            await cleanup(f"node {pid}", signal(pid, "KILL"))
        for process in processes:
            if process.returncode is None:
                await cleanup(f"process group {process.pid}", kill_group(process))
        if task is not None and not task.done():
            task.cancel()
            await cleanup("start task", asyncio.gather(task, return_exceptions=True))

        await cleanup("synthetic mTLS harness", harness.close())
        _raise_cleanup_errors(failures, original)


@pytest.mark.skipif(
    not os.environ.get("WHATSAPP_COMBINED_LOCK") or not os.environ.get("WHATSAPP_COMBINED_NODE"),
    reason="requires the isolated protected synthetic ownership fixture",
)
async def test_real_admission_http_lost_response_writes_fake_socket_once(
    db: AsyncSession, engine: AsyncEngine, monkeypatch
):
    import json
    from uuid import uuid4

    from app.clients import whatsapp_personal_bridge as bridge_client
    from app.db import session as sessions
    from app.db.models.channel_bot import ChannelBot
    from app.repositories import channel_identity
    from app.services.channel_bot import seal_bot_token, unseal_bot_token
    from app.services.channels.base import OutgoingMessage
    from app.services.channels.whatsapp_personal import WhatsAppPersonalAdapter

    lock = os.environ["WHATSAPP_COMBINED_LOCK"]
    node = os.environ["WHATSAPP_COMBINED_NODE"]
    bridge_dir = Path(lock).parent
    assert bridge_dir == Path("/bridge-ownership-proof")
    secret = "synthetic-test-secret-0123456789-abcdef"
    owner, org = await seed_member(db)
    org.whatsapp_personal_enabled = True
    account_id, generation = uuid4(), uuid4()
    marker = json.dumps(
        {
            "version": 1,
            "account_id": str(account_id),
            "generation": str(generation),
            "organization_id": str(org.id),
            "owner_user_id": str(owner.id),
        }
    )
    sealed = seal_bot_token(marker, organization_id=org.id)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted=sealed.ciphertext,
        secret_key_version=sealed.key_version,
        account_id=account_id,
        generation=generation,
    )
    account.state = "authenticated"
    account.self_jid = "1@s.whatsapp.net"
    await channel_identity.create(
        db,
        platform="whatsapp_personal",
        platform_user_id=account.self_jid,
        server_url=str(account_id),
        user_id=owner.id,
    )
    bot = await db.get(ChannelBot, account_id)
    assert bot is not None
    token = unseal_bot_token(bot)
    await db.commit()
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def worker_db():
        async with factory() as session, session.begin():
            yield session

    harness = SignedMtlsHarness(monkeypatch, factory, secret)
    await harness.start_backend()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    try:
        process = await asyncio.create_subprocess_exec(
            "sudo",
            "-n",
            "-u",
            "nobody",
            "env",
            f"WHATSAPP_BRIDGE_LOCK_PATH={lock}",
            f"WHATSAPP_BRIDGE_JOURNAL_PATH={lock}.journal",
            f"WHATSAPP_BRIDGE_SHARED_SECRET={secret}",
            *harness.node_environment(),
            f"WHATSAPP_BRIDGE_PORT={port}",
            "WHATSAPP_TEST_REPLY=1",
            "/usr/bin/python3",
            "process_ownership.py",
            "exec",
            node,
            "--import",
            "./quiet.ts",
            "synthetic_owned_start.ts",
            cwd=str(bridge_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except BaseException:
        await harness.close()
        raise
    pending = None
    harness.children = [process]
    harness.phase = "owner-starting"
    writes = 0
    paused = asyncio.Event()
    resume = asyncio.Event()

    async def forward(reader, writer, drop_state=None):
        nonlocal writes
        upstream_writer = None
        try:
            request_head = await reader.readuntil(b"\r\n\r\n")
            length = next(
                (
                    int(line.split(b":", 1)[1])
                    for line in request_head.split(b"\r\n")
                    if line.lower().startswith(b"content-length:")
                ),
                0,
            )
            body = await reader.readexactly(length)
            if b"synthetic-late" in body:
                paused.set()
                await resume.wait()
            upstream_reader, upstream_writer = await asyncio.open_connection("127.0.0.1", port)
            upstream_writer.write(request_head + body)
            await upstream_writer.drain()
            response_head, response_body = await read_http_message(upstream_reader, response=True)
            is_send = (
                request_head.startswith(b"POST ") and b"/send " in request_head.split(b"\r\n", 1)[0]
            )
            if is_send:
                writes += 1
            if drop_state is not None:
                assert is_send and writes == 1 and drop_state["outcome"] is None
                drop_state["outcome"] = "response-omitted"
            else:
                lines = [
                    line
                    for line in response_head.split(b"\r\n")
                    if line and not line.lower().startswith(b"connection:")
                ]
                writer.write(b"\r\n".join(lines) + b"\r\nConnection: close\r\n\r\n" + response_body)
                await writer.drain()
                return ResponseObservation(
                    framing=framing_kind(response_head),
                    framed_read=True,
                    drained=True,
                    complete=response_has_explicit_boundary(response_head),
                )
        finally:
            await close_writers_preserving_error(upstream_writer)

    try:
        await harness.start_bridge_proxy(port, handler=forward)
        origin = f"https://127.0.0.1:{harness.bridge_port}"
        await _child_ready(process)
        harness.phase = "owner-ready"
        async with harness.client(timeout=10) as client:
            boot = (await client.get(f"{origin}/internal/v1/boot")).json()["boot_id"]
            response = await client.post(
                f"{origin}/internal/v1/accounts/{account_id}/start",
                json={"generation": str(generation), "boot_id": boot, "allowed_chats": []},
            )
            assert response.status_code == 200
        assert await asyncio.wait_for(process.stdout.readline(), 10) == b"socket-created\n"
        assert await asyncio.wait_for(process.stdout.readline(), 10) == b"callback-message\n"
        assert await asyncio.wait_for(process.stdout.readline(), 10) == b"callback-message\n"
        monkeypatch.setattr(sessions, "get_worker_db_context", worker_db)
        monkeypatch.setattr(bridge_client, "_origin", lambda **_: origin)
        monkeypatch.setattr(bridge_client, "_tls_context", harness.client_context)
        monkeypatch.setattr(bridge_client.settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
        monkeypatch.setattr(
            type(bridge_client.settings),
            "whatsapp_bridge_secret",
            lambda self, direction: harness.control_secret if direction == "control" else secret,
        )
        message = OutgoingMessage(
            platform_chat_id="1@s.whatsapp.net",
            text="synthetic reply",
            reply_to_message_id="synthetic-inbound",
        )
        adapter = WhatsAppPersonalAdapter()
        drop_origin, drop = await harness.start_one_shot("first-send-drop", forward)
        original_post = bridge_client.WhatsAppPersonalBridgeClient._post
        route_first_send = RouteFirstSend(original_post, drop_origin)

        async def route(self, *args):
            return await route_first_send(self, *args)

        monkeypatch.setattr(bridge_client.WhatsAppPersonalBridgeClient, "_post", route)
        with pytest.raises(bridge_client.WhatsAppPersonalBridgeError, match="send_unconfirmed"):
            harness.phase = "intentional-response-drop"
            await adapter.send_message(token, message)
        await harness.connections.drain()
        assert route_first_send.redirects == 1 and drop["accepted"] == 1
        assert drop["identity"].operation == "first-send-drop"
        assert drop["outcome"] == "response-omitted"
        if "downstream_reset" in drop:
            identity, stage, error = drop["downstream_reset"]
            assert identity == drop["identity"] and stage == "wait_closed"
            assert isinstance(error, ConnectionResetError)
        assert await asyncio.wait_for(process.stdout.readline(), 10) == b"socket-write\n"
        with pytest.raises(bridge_client.WhatsAppPersonalBridgeError, match="send_unconfirmed"):
            await adapter.send_message(token, message)
        assert writes == 2
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(process.stdout.readline(), 0.3)

        # This sender passed database admission but has not reached the bridge.
        late = OutgoingMessage(
            platform_chat_id="1@s.whatsapp.net",
            text="late answer",
            reply_to_message_id="synthetic-late",
        )
        pending = asyncio.create_task(adapter.send_message(token, late))
        harness.phase = "paused-late-send"
        await asyncio.wait_for(paused.wait(), 10)
        async with factory() as unlink_db, unlink_db.begin():
            accepted = await WhatsAppPersonalLinkingService(unlink_db).unlink(
                AuthContext(user_id=owner.id, organization_id=org.id, role="owner")
            )
            assert accepted.state == "unlink_pending"
        operation_id, epoch, _ = await harness.erase_lease(org.id, owner.id, account_id, generation)
        async with harness.client(timeout=10) as client:
            closed = await client.post(
                f"{origin}/internal/v1/accounts/{account_id}/stop",
                json={
                    "generation": str(generation),
                    "boot_id": boot,
                    "logout": True,
                    "local_proof": True,
                    "operation_id": str(operation_id),
                    "owner_epoch": epoch,
                },
            )
            assert closed.status_code == 200
            assert closed.json()["closure"] == "tracked_closed"
            assert closed.json()["revocation"] == "fsynced"
        assert await asyncio.wait_for(process.stdout.readline(), 10) == b"socket-closed\n"
        resume.set()
        with pytest.raises(bridge_client.WhatsAppPersonalBridgeError, match="send_unconfirmed"):
            await asyncio.wait_for(pending, 10)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(process.stdout.readline(), 0.3)
    finally:
        original = sys.exception()
        harness.phase = "cleanup"
        resume.set()
        failures = []

        async def cleanup(label, action):
            try:
                await asyncio.wait_for(action, 15)
            except Exception as exc:
                _record_cleanup_error(failures, label, exc)

        async def kill_group():
            killer = await asyncio.create_subprocess_exec(
                "sudo", "-n", "kill", "-KILL", "--", f"-{process.pid}"
            )
            try:
                await asyncio.wait_for(killer.wait(), 5)
            except TimeoutError:
                killer.kill()
                await asyncio.wait_for(killer.wait(), 5)
                raise
            await asyncio.wait_for(process.wait(), 10)

        if pending is not None and not pending.done():
            pending.cancel()
            await cleanup("pending send", asyncio.gather(pending, return_exceptions=True))
        if process.returncode is None:
            await cleanup("process group", kill_group())
        await cleanup("synthetic mTLS harness", harness.close())
        _raise_cleanup_errors(failures, original)


@pytest.mark.parametrize("branch", ["command", "rate_limit", "turn", "turn_failure", "workflow"])
async def test_real_postgres_admission_releases_locks_before_reply(
    db: AsyncSession, engine: AsyncEngine, monkeypatch, branch
):
    import json
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from app.clients.whatsapp_personal_bridge import WhatsAppPersonalBridgeClient
    from app.core.config import settings
    from app.core.exceptions import BadRequestError
    from app.db import session as sessions
    from app.repositories import channel_identity
    from app.services.channel_bot import seal_bot_token
    from app.services.channels import observation, router
    from app.services.channels.whatsapp_personal import WhatsAppPersonalAdapter
    from app.worker.jobs import ChannelMessage
    from app.worker.tasks import channel_tasks

    owner, org = await seed_member(db)
    org.whatsapp_personal_enabled = True
    account_id, generation = uuid4(), uuid4()
    marker = json.dumps(
        {
            "version": 1,
            "account_id": str(account_id),
            "generation": str(generation),
            "organization_id": str(org.id),
            "owner_user_id": str(owner.id),
        }
    )
    sealed = seal_bot_token(marker, organization_id=org.id)
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted=sealed.ciphertext,
        secret_key_version=sealed.key_version,
        account_id=account_id,
        generation=generation,
    )
    account.state = "authenticated"
    account.self_jid = "1@s.whatsapp.net"
    identity = await channel_identity.create(
        db,
        platform="whatsapp_personal",
        platform_user_id=account.self_jid,
        server_url=str(account_id),
        user_id=owner.id,
    )
    await db.commit()
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def managed():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async def lock_during_command(_self, _text, incoming, _bot, session, _identity, _admit):
        # Simulate a command or preceding route step that takes the joined row locks.
        await WhatsAppPersonalBridgeService(session).authorize_queued(
            account_id, generation, incoming.platform_chat_id, incoming.platform_user_id
        )
        return "synthetic command" if branch == "command" else None

    async def route(incoming, session):
        instance = router.ChannelMessageRouter()
        if branch in ("turn", "turn_failure"):
            from app.repositories import channel_bot_repo
            from app.services.channels.mentions import AnsweredTurn

            bot = await channel_bot_repo.get_for_inbound(session, account_id)

            async def answer():
                await WhatsAppPersonalBridgeService(session).authorize_queued(
                    account_id, generation, incoming.platform_chat_id, incoming.platform_user_id
                )
                if branch == "turn_failure":
                    raise BadRequestError(message="synthetic refusal")
                return AnsweredTurn(text="synthetic answer")

            await instance._run_turn(
                bot,
                incoming,
                session,
                run=answer(),
                handle=lambda: None,
                files=[],
                file_refusals=[],
            )
        elif branch == "workflow":
            from app.repositories import channel_bot_repo
            from app.services.workflow_execution.exceptions import WorkflowAdmissionQuotaError

            bot = await channel_bot_repo.get_for_inbound(session, account_id)

            async def refuse_workflow(_self, _bot, event, *, sender_user_id):
                await WhatsAppPersonalBridgeService(session).authorize_queued(
                    account_id, generation, event.platform_chat_id, event.platform_user_id
                )
                raise WorkflowAdmissionQuotaError(
                    scope="organization", limit=1, outstanding=1, requested=1
                )

            monkeypatch.setattr(
                router.WorkflowExposureService, "receive_channel_message", refuse_workflow
            )
            await instance._start_workflow(bot, incoming, identity, session, files=[])
        else:
            await instance._route_inner(incoming, session)

    monkeypatch.setattr(settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    monkeypatch.setattr(channel_tasks, "get_db_context", managed)
    monkeypatch.setattr(sessions, "get_worker_db_context", managed)
    monkeypatch.setattr(channel_tasks, "_route_inbound", route)
    monkeypatch.setattr(observation, "observe", AsyncMock())
    monkeypatch.setattr(router.ChannelMessageRouter, "resolve_addressing", AsyncMock())
    monkeypatch.setattr(router.ChannelMessageRouter, "_check_access", lambda *_: None)
    monkeypatch.setattr(
        router.ChannelMessageRouter, "_resolve_identity", AsyncMock(return_value=identity)
    )
    monkeypatch.setattr(router.ChannelMessageRouter, "_handle_command", lock_during_command)
    monkeypatch.setattr(
        router.ChannelMessageRouter, "_sender_is_active_member", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        router.ChannelMessageRouter, "_resolve_session", AsyncMock(return_value=object())
    )
    monkeypatch.setattr(
        router.ChannelMessageRouter,
        "_check_rate_limit",
        AsyncMock(side_effect=BadRequestError(message="synthetic rate limit")),
    )
    monkeypatch.setattr(router, "get_adapter", lambda _: WhatsAppPersonalAdapter())
    send = AsyncMock(return_value="synthetic-outbound")
    monkeypatch.setattr(WhatsAppPersonalBridgeClient, "send", send)
    job = ChannelMessage(
        receipt_id=uuid4(),
        organization_id=org.id,
        bot_id=account_id,
        authorization_generation=generation,
        platform="whatsapp_personal",
        platform_user_id="1@s.whatsapp.net",
        platform_chat_id="1@s.whatsapp.net",
        chat_type="private",
        text="synthetic",
        message_id="synthetic-inbound",
    )
    await asyncio.wait_for(channel_tasks.process_channel_message(job), timeout=5)
    send.assert_awaited_once()


async def test_real_postgres_selected_peer_removal_blocks_later_send(db: AsyncSession, monkeypatch):
    import json

    from sqlalchemy import delete

    from app.core.config import settings
    from app.core.vault import VaultScope, seal
    from app.db.models.organization import OrganizationMember
    from app.repositories import channel_identity

    owner, org = await seed_member(db)
    peer, _ = await seed_member(db)
    org.whatsapp_personal_enabled = True
    db.add(OrganizationMember(organization_id=org.id, user_id=peer.id, role="member"))
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.state = "authenticated"
    account.self_jid = "1@s.whatsapp.net"
    account.allowed_chats_encrypted = seal(
        json.dumps(["2@s.whatsapp.net"]),
        scope=VaultScope.channel_account(
            organization_id=org.id, account_id=account.id, owner_user_id=owner.id
        ),
        key_version=account.secret_key_version,
    ).ciphertext
    await channel_identity.create(
        db,
        platform="whatsapp_personal",
        platform_user_id="2@s.whatsapp.net",
        server_url=str(account.id),
        user_id=peer.id,
    )
    monkeypatch.setattr(settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    service = WhatsAppPersonalBridgeService(db)
    await service.authorize_queued(
        account.id, account.authorization_generation, "2@s.whatsapp.net", "2@s.whatsapp.net"
    )
    await db.execute(
        delete(OrganizationMember).where(
            OrganizationMember.organization_id == org.id, OrganizationMember.user_id == peer.id
        )
    )
    await db.flush()
    with pytest.raises(AuthorizationError):
        await service.authorize_queued(
            account.id, account.authorization_generation, "2@s.whatsapp.net", "2@s.whatsapp.net"
        )


async def test_real_postgres_pacing_queue_persists_and_redacts_terminal_payload(
    db: AsyncSession, engine: AsyncEngine, monkeypatch
):
    from uuid import uuid4

    from sqlalchemy import select

    from app.db.models.background_job import BackgroundJob
    from app.repositories import background_job as job_repo
    from app.services.channels import whatsapp_pacing

    owner, org = await seed_member(db)
    await db.commit()
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def managed():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    monkeypatch.setattr(whatsapp_pacing, "get_db_context", managed)
    account, generation = uuid4(), uuid4()
    assert await whatsapp_pacing.defer_reply(
        organization_id=org.id,
        bot_id=account,
        generation=generation,
        chat_id="1@s.whatsapp.net",
        reply_to="synthetic-inbound",
        text="synthetic answer",
    )
    async with managed() as session:
        result = await session.execute(
            select(BackgroundJob).where(BackgroundJob.kind == "deferred-whatsapp-reply")
        )
        job = result.scalar_one()
        assert job.status == "queued" and job.max_attempts == 1
        assert job.payload["reply_to"] == "synthetic-inbound"
        job.status = "running"
        job.attempts = 1
        await session.flush()
        assert await job_repo.complete(session, job.id, fence=1)
    async with managed() as session:
        job = (
            await session.execute(
                select(BackgroundJob).where(BackgroundJob.kind == "deferred-whatsapp-reply")
            )
        ).scalar_one()
        assert job.status == "succeeded"
        assert job.payload["chat_id"] == job.payload["reply_to"] == job.payload["text"] == ""


@pytest.mark.skipif(
    not os.environ.get("WHATSAPP_COMBINED_LOCK") or not os.environ.get("WHATSAPP_COMBINED_NODE"),
    reason="requires the isolated protected synthetic ownership fixture",
)
async def test_recovery_admission_unlink_restart_and_fresh_generation(
    db: AsyncSession, engine: AsyncEngine, monkeypatch
):
    import json

    from app.core.config import settings
    from app.core.vault import VaultScope, seal
    from app.services import whatsapp_personal_bridge as bridge_service

    lock = os.environ["WHATSAPP_COMBINED_LOCK"]
    node = os.environ["WHATSAPP_COMBINED_NODE"]
    bridge_dir = Path(lock).parent
    assert bridge_dir == Path("/bridge-ownership-proof")
    secret = "synthetic-test-secret-0123456789-abcdef"
    owner, org = await seed_member(db)
    org.whatsapp_personal_enabled = True

    async def create_account(session, user_id):
        account = await whatsapp_personal_provisioning.create_pair(
            session,
            organization_id=org.id,
            user_id=user_id,
            consent_version="synthetic-test-v1",
            token_encrypted="synthetic-envelope",
            secret_key_version=1,
        )
        account.state = "authenticated"
        account.auth_state_encrypted = seal(
            json.dumps({"creds": {"noiseKey": {}}, "keys": {}}),
            scope=VaultScope.channel_account(
                organization_id=org.id, account_id=account.id, owner_user_id=user_id
            ),
            key_version=account.secret_key_version,
        ).ciphertext
        return account

    account = await create_account(db, owner.id)
    account_id, generation = account.id, account.authorization_generation
    await db.commit()
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
    monkeypatch.setattr(bridge_service, "available_for_start", lambda: True)
    approved = asyncio.Event()
    release = asyncio.Event()
    first_admission = True

    async def after_response(request_head, response_head):
        nonlocal first_admission
        if (
            first_admission
            and b"/recovery-admission " in request_head.split(b"\r\n", 1)[0]
            and response_head.startswith(b"HTTP/1.1 200")
        ):
            first_admission = False
            approved.set()
            await release.wait()

    harness = SignedMtlsHarness(monkeypatch, factory, secret)
    await harness.start_backend()
    await harness.start_backend_pause_proxy(after_response)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    await harness.start_bridge_proxy(port)
    origin = f"https://127.0.0.1:{harness.bridge_port}"
    processes = []
    harness.children = processes
    tasks = []

    async def launch(expect_failure=False):
        harness.phase = "launch"
        process = await asyncio.create_subprocess_exec(
            "sudo",
            "-n",
            "-u",
            "nobody",
            "env",
            f"WHATSAPP_BRIDGE_LOCK_PATH={lock}",
            f"WHATSAPP_BRIDGE_JOURNAL_PATH={lock}.journal",
            f"WHATSAPP_BRIDGE_SHARED_SECRET={secret}",
            *harness.node_environment(),
            f"WHATSAPP_BRIDGE_PORT={port}",
            "WHATSAPP_TEST_RECOVERY=1",
            "WHATSAPP_TEST_AUTO_RECONNECT=1",
            "/usr/bin/python3",
            "process_ownership.py",
            "exec",
            node,
            "--import",
            "./quiet.ts",
            "synthetic_owned_start.ts",
            cwd=str(bridge_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        processes.append(process)
        if expect_failure:
            assert await asyncio.wait_for(process.wait(), 10) != 0
            assert process.stderr is not None
            assert b"Bridge ownership unavailable" in await asyncio.wait_for(
                process.stderr.read(), 10
            )
            return process, None
        line = await _child_ready(process)
        return process, int(line.removeprefix(b"ready:"))

    async def kill_group(process):
        harness.phase = "intentional-child-kill"
        harness.events.add("child-kill-requested")
        killer = await asyncio.create_subprocess_exec(
            "sudo", "-n", "kill", "-KILL", "--", f"-{process.pid}"
        )
        try:
            await asyncio.wait_for(killer.wait(), 5)
        except TimeoutError:
            killer.kill()
            await asyncio.wait_for(killer.wait(), 5)
            raise
        await asyncio.wait_for(process.wait(), 10)
        harness.events.add("child-kill-completed")

    try:
        first, first_pid = await launch()
        harness.phase = "owner-ready"
        async with AsyncExitStack() as clients:

            async def client_scope_exit():
                harness.events.add("client-scope-exit")

            clients.push_async_callback(client_scope_exit)
            client = await clients.enter_async_context(harness.client(timeout=20))
            boot = (await client.get(f"{origin}/internal/v1/boot")).json()["boot_id"]
            path = f"{origin}/internal/v1/accounts/{account_id}"
            from uuid import UUID

            from app.clients.whatsapp_personal_bridge import WhatsAppPersonalBridgeClient

            invalid_body = json.dumps(
                {"generation": str(generation), "boot_id": boot, "allowed_chats": []},
                separators=(",", ":"),
            ).encode()
            invalid_path = f"/internal/v1/accounts/{account_id}/start"
            invalid_headers = WhatsAppPersonalBridgeClient._headers(
                "POST", invalid_path, invalid_body, UUID(boot), account_id, generation
            )
            invalid_headers["x-bridge-signature"] = "0" * 64
            async with httpx.AsyncClient(verify=harness.client_context(), trust_env=False) as raw:
                invalid = await raw.post(
                    f"{origin}{invalid_path}", content=invalid_body, headers=invalid_headers
                )
                assert invalid.status_code == 401
            initial = await client.post(
                f"{path}/start",
                json={"generation": str(generation), "boot_id": boot, "allowed_chats": []},
            )
            assert initial.status_code == 200
            assert await asyncio.wait_for(first.stdout.readline(), 10) == b"socket-created\n"
            signal = await asyncio.create_subprocess_exec(
                "sudo", "-n", "kill", "-USR1", str(first_pid)
            )
            try:
                assert await asyncio.wait_for(signal.wait(), 5) == 0
            except TimeoutError:
                signal.kill()
                await asyncio.wait_for(signal.wait(), 5)
                raise
            await asyncio.wait_for(approved.wait(), 10)
            await launch(expect_failure=True)
            async with factory() as session, session.begin():
                result = await WhatsAppPersonalLinkingService(session).unlink(
                    AuthContext(user_id=owner.id, organization_id=org.id, role="owner")
                )
                assert result.state == "unlink_pending"
            operation_id, epoch, _ = await harness.erase_lease(
                org.id, owner.id, account_id, generation
            )
            stopped = asyncio.create_task(
                client.post(
                    f"{path}/stop",
                    json={
                        "generation": str(generation),
                        "boot_id": boot,
                        "logout": True,
                        "local_proof": True,
                        "operation_id": str(operation_id),
                        "owner_epoch": epoch,
                    },
                )
            )
            tasks.append(stopped)
            await asyncio.sleep(0.1)
            assert not stopped.done()
            release.set()
            proof = await asyncio.wait_for(stopped, 10)
            assert proof.status_code == 200
            assert proof.json()["revocation"] == "fsynced"
            assert proof.json()["closure"] == "tracked_closed"
            stale = await client.post(
                f"{path}/stop",
                json={
                    "generation": str(generation),
                    "boot_id": boot,
                    "logout": True,
                    "local_proof": True,
                    "operation_id": str(operation_id),
                    "owner_epoch": epoch - 1,
                },
            )
            assert stale.status_code == 401
            assert await asyncio.wait_for(first.stdout.readline(), 10) == b"socket-created\n"
            assert await asyncio.wait_for(first.stdout.readline(), 10) == b"socket-closed\n"
            await client.aclose()
            harness.events.add("client-close")
            await harness.connections.drain()
            await kill_group(first)
            restarted, _ = await launch()
            client = await clients.enter_async_context(harness.client(timeout=20))
            next_boot = (await client.get(f"{origin}/internal/v1/boot")).json()["boot_id"]
            assert next_boot != boot
            for stale_boot in (boot, next_boot):
                denied = await client.post(
                    f"{path}/recover",
                    json={"generation": str(generation), "boot_id": stale_boot},
                )
                assert denied.status_code in {401, 409}
            fresh_owner, _ = await seed_member(db)
            from app.db.models.organization import OrganizationMember

            db.add(
                OrganizationMember(organization_id=org.id, user_id=fresh_owner.id, role="member")
            )
            fresh = await create_account(db, fresh_owner.id)
            fresh_id, fresh_gen = fresh.id, fresh.authorization_generation
            await db.commit()
            accepted = await client.post(
                f"{origin}/internal/v1/accounts/{fresh_id}/recover",
                json={"generation": str(fresh_gen), "boot_id": next_boot},
            )
            assert accepted.status_code == 200
            assert await asyncio.wait_for(restarted.stdout.readline(), 10) == b"socket-created\n"
            # socket-created only proves the factory ran. The socket-open
            # handler then rechecks the generation (authorize-control),
            # persists auth state and posts the authenticated status, which
            # is what records self_jid. Wait for that terminal callback and
            # drain the proxy before cleanup kills the child: killing it
            # mid-recheck leaves the backend response undeliverable, and
            # the harness drain then fails on the reset downstream.
            from sqlalchemy import select

            from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount

            async with asyncio.timeout(10):
                while True:
                    async with factory() as session:
                        self_jid = await session.scalar(
                            select(WhatsAppPersonalAccount.self_jid).where(
                                WhatsAppPersonalAccount.id == fresh_id
                            )
                        )
                    if self_jid is not None:
                        break
                    await asyncio.sleep(0.05)
            assert self_jid == "1@s.whatsapp.net"
            await client.aclose()
            harness.events.add("client-close")
            await harness.connections.drain()
    finally:
        original = sys.exception()
        harness.phase = "cleanup"
        release.set()
        failures = []
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 10)
            except Exception as exc:
                _record_cleanup_error(failures, "requests", exc)
        for process in processes:
            if process.returncode is None:
                try:
                    await asyncio.wait_for(kill_group(process), 15)
                except Exception as exc:
                    _record_cleanup_error(failures, "process", exc)
        try:
            await asyncio.wait_for(harness.close(), 15)
        except Exception as exc:
            _record_cleanup_error(failures, "synthetic mTLS harness", exc)
        if original is not None:
            harness.events.note(original)
        for error in failures:
            harness.events.note(error)
        _raise_cleanup_errors(failures, original)


@pytest.mark.parametrize("reason", ["org", "member", "owner", "consent", "generation", "bot"])
async def test_recovery_admission_requires_live_owner_org_consent_and_generation(
    db: AsyncSession, reason: str
):
    from sqlalchemy import delete

    from app.db.models.channel_bot import ChannelBot
    from app.db.models.organization import OrganizationMember
    from app.repositories import whatsapp_personal_bridge as bridge_repo

    owner, org = await seed_member(db)
    org.whatsapp_personal_enabled = True
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.state = "authenticated"
    account.auth_state_encrypted = "synthetic-sealed"
    await db.flush()
    generation = account.authorization_generation
    assert await bridge_repo.recovery_candidate(db, account_id=account.id, generation=generation)
    if reason == "org":
        org.whatsapp_personal_enabled = False
    elif reason == "member":
        await db.execute(
            delete(OrganizationMember).where(
                OrganizationMember.organization_id == org.id, OrganizationMember.user_id == owner.id
            )
        )
    elif reason == "owner":
        owner.is_active = False
    elif reason == "consent":
        account.consent_version = ""
    elif reason == "generation":
        generation = uuid4()
    else:
        bot = await db.get(ChannelBot, account.id)
        assert bot is not None
        bot.is_active = False
    await db.flush()
    assert (
        await bridge_repo.recovery_candidate(db, account_id=account.id, generation=generation)
        is None
    )


async def test_pairing_recovery_requires_a_persisted_snapshot(db: AsyncSession):
    from app.repositories import whatsapp_personal_bridge as bridge_repo

    owner, org = await seed_member(db)
    org.whatsapp_personal_enabled = True
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    generation = account.authorization_generation
    assert (
        await bridge_repo.recovery_candidate(db, account_id=account.id, generation=generation)
        is None
    )
    account.auth_state_encrypted = "synthetic-sealed"
    await db.flush()
    assert await bridge_repo.recovery_candidate(db, account_id=account.id, generation=generation)


async def test_recovery_admission_revalidates_after_account_row_lock(
    db: AsyncSession, engine: AsyncEngine
):
    from sqlalchemy import select

    from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount
    from app.repositories import whatsapp_personal_bridge as bridge_repo

    owner, org = await seed_member(db)
    org.whatsapp_personal_enabled = True
    account = await whatsapp_personal_provisioning.create_pair(
        db,
        organization_id=org.id,
        user_id=owner.id,
        consent_version="synthetic-test-v1",
        token_encrypted="synthetic-envelope",
        secret_key_version=1,
    )
    account.state = "authenticated"
    account.auth_state_encrypted = "synthetic-sealed"
    account_id, generation = account.id, account.authorization_generation
    await db.commit()
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as holding, factory() as reader:
        await holding.begin()
        locked = (
            await holding.execute(
                select(WhatsAppPersonalAccount)
                .where(WhatsAppPersonalAccount.id == account_id)
                .with_for_update()
            )
        ).scalar_one()
        pending = asyncio.create_task(
            bridge_repo.recovery_candidate(reader, account_id=account_id, generation=generation)
        )
        try:
            await asyncio.sleep(0.1)
            assert not pending.done()
            locked.state = "disconnected"
            await holding.commit()
            assert await asyncio.wait_for(pending, 10) is None
        finally:
            if not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
