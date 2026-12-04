"""One synthetic PostgreSQL unlink across a suspended exclusive bridge owner."""

import asyncio
import http.server
import os
import socket
import threading
from contextlib import asynccontextmanager, suppress
from pathlib import Path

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
from tests.integration.workflow_run_support import seed_member

pytestmark = [pytest.mark.anyio, pytest.mark.security]


class SyntheticBackend(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.send_response(403)
        self.end_headers()

    def log_message(self, *_):
        pass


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

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SyntheticBackend)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    headers = {"authorization": f"Bearer {secret}"}
    processes = []
    node_pids = []

    async def launch(*, pause: bool):
        args = [
            "sudo",
            "-n",
            "-u",
            "nobody",
            "env",
            f"WHATSAPP_BRIDGE_LOCK_PATH={lock}",
            f"WHATSAPP_BRIDGE_JOURNAL_PATH={lock}.journal",
            f"WHATSAPP_BRIDGE_SHARED_SECRET={secret}",
            f"BACKEND_URL=http://127.0.0.1:{server.server_port}",
            f"WHATSAPP_BRIDGE_PORT={port}",
            f"WHATSAPP_TEST_PAUSE_FACTORY={int(pause)}",
            "/usr/bin/python3",
            "process_ownership.py",
            "exec",
            node,
            "--import",
            "./quiet.ts",
            "synthetic_owned_start.ts",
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
        assert process.stdout is not None
        line = await asyncio.wait_for(process.stdout.readline(), 10)
        assert line.startswith(b"ready:"), line
        pid = int(line.removeprefix(b"ready:"))
        node_pids.append(pid)
        return pid

    async def signal(pid, name):
        result = await asyncio.create_subprocess_exec("sudo", "-n", "kill", f"-{name}", str(pid))
        assert await result.wait() == 0

    async def kill_group(process):
        killer = await asyncio.create_subprocess_exec(
            "sudo", "-n", "kill", "-KILL", "--", f"-{process.pid}"
        )
        await killer.wait()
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
        async with httpx.AsyncClient(timeout=20.0) as client:
            boot_id = (await client.get(f"{origin}/internal/v1/boot", headers=headers)).json()[
                "boot_id"
            ]
            response = await client.post(
                f"{origin}/internal/v1/accounts/{account_id}/start",
                headers=headers,
                json={"generation": str(generation), "boot_id": boot_id, "allowed_chats": []},
            )
            assert response.status_code == 200

    monkeypatch.setattr(linking.WhatsAppPersonalBridgeClient, "start", start_on_real_owner)
    task = None
    try:
        first = await launch(pause=True)
        first_pid = await ready(first)
        task = asyncio.create_task(WhatsAppPersonalCleanupService().start(job))
        assert first.stdout is not None
        assert await asyncio.wait_for(first.stdout.readline(), 10) == b"factory-paused\n"
        await wait_stopped(first_pid)
        assert not task.done()
        async with factory() as unlink_db, unlink_db.begin():
            accepted = await WhatsAppPersonalLinkingService(unlink_db).unlink(ctx)
            assert accepted.state == "unlink_pending"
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
        async with httpx.AsyncClient(timeout=0.3) as client:
            with pytest.raises(httpx.TimeoutException):
                await client.post(
                    f"{origin}/internal/v1/accounts/{job.account_id}/stop",
                    headers=headers,
                    json={
                        "generation": str(job.generation),
                        "boot_id": boot_id,
                        "logout": True,
                        "local_proof": True,
                    },
                )
        await signal(first_pid, "CONT")
        await asyncio.wait_for(task, 10)
        assert await asyncio.wait_for(first.stdout.readline(), 10) == b"socket-created\n"
        async with httpx.AsyncClient(timeout=10.0) as client:
            proof = await client.post(
                f"{origin}/internal/v1/accounts/{job.account_id}/stop",
                headers=headers,
                json={
                    "generation": str(job.generation),
                    "boot_id": boot_id,
                    "logout": True,
                    "local_proof": True,
                },
            )
            assert proof.status_code == 200
            assert proof.json()["closure"] == "tracked_closed"
            assert proof.json()["revocation"] == "fsynced"
            assert await asyncio.wait_for(first.stdout.readline(), 10) == b"socket-closed\n"
            await signal(first_pid, "KILL")
            await kill_group(first)
            node_pids.remove(first_pid)
            restarted = await launch(pause=False)
            restarted_pid = await ready(restarted)
            next_boot = (await client.get(f"{origin}/internal/v1/boot", headers=headers)).json()[
                "boot_id"
            ]
            assert next_boot != boot_id
            body = {"generation": str(job.generation), "allowed_chats": []}
            old = await client.post(
                f"{origin}/internal/v1/accounts/{job.account_id}/start",
                headers=headers,
                json={**body, "boot_id": boot_id},
            )
            revoked = await client.post(
                f"{origin}/internal/v1/accounts/{job.account_id}/start",
                headers=headers,
                json={**body, "boot_id": next_boot},
            )
            assert old.status_code == revoked.status_code == 409
            await signal(restarted_pid, "KILL")
            await kill_group(restarted)
            node_pids.remove(restarted_pid)
    finally:
        for pid in node_pids:
            with suppress(AssertionError):
                await signal(pid, "KILL")
        for process in processes:
            if process.returncode is None:
                await kill_group(process)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        server.shutdown()
        server.server_close()
        thread.join()
