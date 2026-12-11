"""Synthetic mTLS boundary and real database-backed bridge routes for #319."""

import asyncio
import json
import logging
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import httpx
import uvicorn
from pydantic import SecretStr
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.routes.v1 import _whatsapp_personal_bridge_transport as transport
from app.clients import whatsapp_personal_bridge as bridge_client
from app.core.config import settings
from app.db.models.whatsapp_bridge_owner import WhatsAppBridgeOwner
from app.db.session import get_db_session
from app.repositories import (
    whatsapp_bridge_owner,
    whatsapp_cleanup_operation,
    whatsapp_personal_cleanup,
)
from app.services.whatsapp_bridge_receipt import get_receipt_session_factory
from app.whatsapp_bridge_target_guard import require_matching_bridge_targets
from app.whatsapp_private import app
from tests.integration.proxy_task_ownership import (
    ProxyTasks,
    ResponseObservation,
    close_one_shot_writer,
    close_writers_preserving_error,
    pump_both,
    read_http_message,
    response_has_explicit_boundary,
)

logger = logging.getLogger(__name__)


class SyntheticEvents:
    """Bounded, content-free ordering evidence; rendered only on failure."""

    _allowed = frozenset(
        {
            "request-start",
            "response-read",
            "response-headers-sent",
            "drain-error",
            "client-close",
            "client-scope-exit",
            "child-kill-requested",
            "child-kill-completed",
            "node-cancel-entered",
            "node-cancel-invoked",
            "node-cancel-completed",
        }
    )

    def __init__(self):
        self.events = deque(maxlen=128)
        self.order = 0

    def add(self, event, sequence=0):
        if event not in self._allowed or not isinstance(sequence, int) or sequence < 0:
            raise ValueError("unsupported synthetic event")
        self.order += 1
        self.events.append((self.order, time.monotonic_ns(), event, sequence))

    def note(self, error):
        error.add_note(f"synthetic ordered events (bounded, oldest first): {list(self.events)!r}")


def _note_backend_delivery_error(error, head, request_phase, error_phase, sequence):
    """Record only allowlisted operation and phase labels, never request contents."""
    operations = {
        b"owner-epoch",
        b"register-owner",
        b"authorize-control",
        b"auth-state",
        b"status",
        b"message",
        b"recovery-admission",
    }
    phases = {"setup", "launch", "owner-ready", "intentional-child-kill", "cleanup"}
    parts = head.split(b"\r\n", 1)[0].split(b" ")
    tail = parts[1].split(b"?", 1)[0].rsplit(b"/", 1)[-1] if len(parts) >= 2 else b""
    operation = tail.decode("ascii") if tail in operations else "other"
    started = request_phase if request_phase in phases else "other"
    failed = error_phase if error_phase in phases else "other"
    error.add_note(
        f"synthetic backend sequence={sequence} operation={operation} request_phase={started} "
        f"error_phase={failed} backend_response_read=True downstream_drain_complete=False"
    )


@dataclass(frozen=True)
class OneShotIdentity:
    operation: str
    connection_id: str


class SignedControl(httpx.Auth):
    """Use the production signer for every synthetic control request."""

    def auth_flow(self, request):
        path = request.url.path
        if path == "/internal/v1/boot":
            boot = account = generation = UUID(int=0)
        else:
            account = UUID(path.split("/")[4])
            if request.method == "GET":
                boot = UUID(request.url.params["boot_id"])
                generation = UUID(request.url.params["generation"])
            else:
                payload = json.loads(request.content)
                boot = UUID(payload["boot_id"])
                generation = UUID(payload["generation"])
        request.headers.update(
            bridge_client.WhatsAppPersonalBridgeClient._headers(
                request.method, path, request.content, boot, account, generation
            )
        )
        yield request


class SignedMtlsHarness:
    """Disposable identities, real private ASGI routes and loopback TLS proxy."""

    def __init__(self, monkeypatch, session_factory, secret: str):
        self.monkeypatch = monkeypatch
        self.session_factory = session_factory
        # The shared secret is the callback direction (bridge to backend);
        # production requires a distinct control secret (backend to bridge).
        self.secret = secret
        self.control_secret = f"{secret}-control"
        self.directory = Path(tempfile.mkdtemp(prefix="wa-synthetic-tls-"))
        self.directory.chmod(0o755)  # Synthetic certs are read by the nobody fixture.
        self.server = None
        self.task = None
        self.proxy = None
        self.backend_proxy = None
        self.one_shots = []
        self.connections = ProxyTasks()
        self.phase = "setup"
        self.backend_operations = 0
        self.events = SyntheticEvents()
        self.children = []

    def proxy_failure(self, stage, error):
        logger.warning(
            "synthetic proxy failure phase=%s stage=%s error=%s child_returncodes=%s",
            self.phase,
            stage,
            type(error).__name__,
            [child.returncode for child in self.children[-8:]],
        )

    def _certificates(self):
        openssl = shutil.which("openssl")
        if openssl is None:
            raise FileNotFoundError("openssl is required for the synthetic mTLS fixture")

        def run(*args):
            # The executable is resolved locally and every argument is fixed fixture input.
            subprocess.run(
                [openssl, *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )

        def path(name):
            return str(self.directory / name)

        run(
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            path("ca.key"),
            "-out",
            path("ca.crt"),
            "-days",
            "1",
            "-subj",
            "/CN=synthetic-test-ca",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
            "-addext",
            "subjectKeyIdentifier=hash",
        )
        for role in ("server", "client"):
            run(
                "req",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                path(f"{role}.key"),
                "-out",
                path(f"{role}.csr"),
                "-subj",
                f"/CN=synthetic-{role}",
            )
            ext = self.directory / f"{role}.ext"
            ext.write_text(
                "basicConstraints=critical,CA:FALSE\n"
                "keyUsage=critical,digitalSignature,keyEncipherment\n"
                "subjectKeyIdentifier=hash\n"
                "authorityKeyIdentifier=keyid,issuer\n"
                + (
                    "subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth\n"
                    if role == "server"
                    else "extendedKeyUsage=clientAuth\n"
                )
            )
            run(
                "x509",
                "-req",
                "-in",
                path(f"{role}.csr"),
                "-CA",
                path("ca.crt"),
                "-CAkey",
                path("ca.key"),
                "-CAcreateserial",
                "-out",
                path(f"{role}.crt"),
                "-days",
                "1",
                "-extfile",
                str(ext),
            )
        for name in ("ca.crt", "client.crt", "client.key"):
            (self.directory / name).chmod(0o644)

    async def start_backend(self):
        try:
            await self._start_backend()
        except BaseException:
            await self.close()
            raise

    async def _start_backend(self):
        self._certificates()
        # Integration schemas use metadata.create_all, not the migration seed.
        async with self.session_factory() as db, db.begin():
            await db.execute(
                insert(WhatsAppBridgeOwner).values(id=1, epoch=0).on_conflict_do_nothing()
            )
        self.monkeypatch.setattr(settings, "WHATSAPP_PERSONAL_BRIDGE_ENABLED", True)
        # The intake gate refuses callbacks unless the staging pilot gate
        # passes; these synthetic children run behind that gate, not around
        # it. The gate itself is covered by the config tests.
        self.monkeypatch.setattr(settings, "WHATSAPP_STAGING_ENABLED", True)
        self.monkeypatch.setattr(settings, "WHATSAPP_PERSONAL_STAGING_ACTIVATION", True)
        self.monkeypatch.setattr(settings, "FRONTEND_URL", "https://agenticos.t3.group")
        self.monkeypatch.setattr(settings, "PUBLIC_BASE_URL", "https://agenticos-api.t3.group")
        self.monkeypatch.setattr(
            type(settings),
            "whatsapp_bridge_secret",
            lambda _settings, direction, secret=self.secret, control=self.control_secret: (
                control if direction == "control" else secret
            ),
        )
        # uvicorn runs with lifespan="off" below, so the private app's
        # startup preflight never executes. Run the same guard and set the
        # same flag the lifespan sets, so the middleware sees the
        # deployment it is written for instead of answering 503.
        migration_url = settings.POSTGRES_MIGRATION_URL
        require_matching_bridge_targets(
            settings.DATABASE_URL_SYNC,
            migration_url.get_secret_value()
            if migration_url is not None
            else settings.DATABASE_URL_SYNC,
        )
        self.monkeypatch.setattr(app.state, "target_preflight_passed", True, raising=False)
        self.monkeypatch.setattr(transport, "_BOOT_REGISTRATION_READY", True)
        self.monkeypatch.setattr(transport, "_BOOT_REGISTRY_FENCING_READY", True)

        async def db_override():
            async with self.session_factory() as session, session.begin():
                yield session

        @asynccontextmanager
        async def receipt_override():
            # Use a separate pool-less engine for this fixture's database, not
            # the application default or the parent transaction's connection.
            engine = create_async_engine(self.session_factory.kw["bind"].url, poolclass=NullPool)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            try:
                async with factory() as session, session.begin():
                    yield session
            finally:
                await engine.dispose()

        self.monkeypatch.setitem(app.dependency_overrides, get_db_session, db_override)
        self.monkeypatch.setitem(
            app.dependency_overrides, get_receipt_session_factory, lambda: receipt_override
        )
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        self.backend_port = sock.getsockname()[1]
        p = self.directory
        config = uvicorn.Config(
            app,
            log_config=None,
            lifespan="off",
            ssl_certfile=str(p / "server.crt"),
            ssl_keyfile=str(p / "server.key"),
            ssl_ca_certs=str(p / "ca.crt"),
            ssl_cert_reqs=ssl.CERT_REQUIRED,
            proxy_headers=False,
        )
        self.server = uvicorn.Server(config)
        self.task = asyncio.create_task(self.server.serve(sockets=[sock]))
        async with asyncio.timeout(10):
            while not self.server.started:
                if self.task.done():
                    await self.task
                    raise RuntimeError("synthetic backend stopped before startup")
                await asyncio.sleep(0.01)

    def _secret_files(self):
        # Production server.ts reads distinct control/callback secret files
        # (each at least 32 bytes); the synthetic child takes the control
        # secret from the environment. The nobody fixture must read both
        # files, like the synthetic certificates.
        files = {}
        for name, value in (
            ("control-secret", self.control_secret),
            ("callback-secret", self.secret),
        ):
            path = self.directory / name
            path.write_text(value)
            path.chmod(0o644)
            files[name] = path
        return files

    def node_environment(self):
        p = self.directory
        secrets = self._secret_files()
        return [
            f"BACKEND_URL=https://127.0.0.1:{self.backend_port}",
            "WHATSAPP_BACKEND_PRIVATE_IP=127.0.0.1",
            f"WHATSAPP_BACKEND_CA_FILE={p / 'ca.crt'}",
            f"WHATSAPP_BACKEND_CLIENT_CERT_FILE={p / 'client.crt'}",
            f"WHATSAPP_BACKEND_CLIENT_KEY_FILE={p / 'client.key'}",
            f"WHATSAPP_BRIDGE_CONTROL_SECRET={self.control_secret}",
            f"WHATSAPP_BRIDGE_CONTROL_SECRET_FILE={secrets['control-secret']}",
            f"WHATSAPP_BRIDGE_CALLBACK_SECRET_FILE={secrets['callback-secret']}",
        ]

    def client_context(self):
        context = ssl.create_default_context(cafile=str(self.directory / "ca.crt"))
        context.load_cert_chain(self.directory / "client.crt", self.directory / "client.key")
        return context

    def server_context(self):
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain(self.directory / "server.crt", self.directory / "server.key")
        context.load_verify_locations(self.directory / "ca.crt")
        context.verify_mode = ssl.CERT_REQUIRED
        return context

    async def start_backend_pause_proxy(self, after_response):
        """Pause only after the actual backend has committed its response."""
        try:
            await self._start_backend_pause_proxy(after_response)
        except BaseException:
            await self.close()
            raise

    async def _start_backend_pause_proxy(self, after_response):
        upstream_port = self.backend_port

        async def forward(reader, writer):
            upstream_writer = None
            response_complete = False
            self.backend_operations += 1
            sequence = self.backend_operations
            request_phase = self.phase
            self.events.add("request-start", sequence)
            try:
                head, body = await read_http_message(reader)
                upstream_reader, upstream_writer = await asyncio.open_connection(
                    "127.0.0.1",
                    upstream_port,
                    ssl=self.client_context(),
                    server_hostname="127.0.0.1",
                )
                upstream_writer.write(head + body)
                await upstream_writer.drain()
                response_head, response_body = await read_http_message(
                    upstream_reader, response=True
                )
                self.events.add("response-read", sequence)
                await after_response(head, response_head)
                lines = [
                    line
                    for line in response_head.split(b"\r\n")
                    if line and not line.lower().startswith(b"connection:")
                ]
                writer.write(b"\r\n".join(lines) + b"\r\nConnection: close\r\n\r\n" + response_body)
                try:
                    await writer.drain()
                except BaseException as error:
                    self.events.add("drain-error", sequence)
                    _note_backend_delivery_error(error, head, request_phase, self.phase, sequence)
                    raise
                response_complete = response_has_explicit_boundary(response_head)
            finally:
                await close_writers_preserving_error(
                    upstream_writer,
                    writer,
                    completed_downstream=writer if response_complete else None,
                    diagnostic_roles=((upstream_writer, "upstream"), (writer, "downstream")),
                    response_complete=response_complete,
                )

        self.backend_proxy = await asyncio.start_server(
            lambda reader, writer: self.connections.start(reader, writer, forward),
            "127.0.0.1",
            0,
            ssl=self.server_context(),
        )
        self.backend_port = self.backend_proxy.sockets[0].getsockname()[1]

    async def start_bridge_proxy(self, bridge_port: int, handler=None):
        try:
            await self._start_bridge_proxy(bridge_port, handler)
        except BaseException:
            await self.close()
            raise

    async def start_one_shot(self, operation, handler, *, close_writer=close_one_shot_writer):
        """Bind exactly one accepted TLS connection to an immutable operation."""
        from uuid import uuid4

        state = {"identity": None, "accepted": 0, "outcome": None}
        server = None

        async def forward(reader, writer):
            try:
                await handler(reader, writer, state)
            finally:
                await close_writer(state, writer)

        def accepted(reader, writer):
            state["accepted"] += 1
            if state["accepted"] != 1:

                async def reject(_reader, _writer):
                    try:
                        raise AssertionError("one-shot listener accepted an extra connection")
                    finally:
                        await close_writers_preserving_error(_writer)

                self.connections.start(reader, writer, reject)
                return
            state["identity"] = OneShotIdentity(operation, str(uuid4()))
            server.close()
            self.connections.start(reader, writer, forward)

        server = await asyncio.start_server(accepted, "127.0.0.1", 0, ssl=self.server_context())
        self.one_shots.append(server)
        return f"https://127.0.0.1:{server.sockets[0].getsockname()[1]}", state

    async def _start_bridge_proxy(self, bridge_port: int, handler=None):
        async def forward(reader, writer):
            upstream_writer = None
            stage = "handler" if handler is not None else "connect"
            response_complete = False
            observation = None
            try:
                if handler is not None:
                    observation = await handler(reader, writer)
                    response_complete = (
                        observation.complete
                        if isinstance(observation, ResponseObservation)
                        else observation is True
                    )
                    return
                upstream_reader, upstream_writer = await asyncio.open_connection(
                    "127.0.0.1", bridge_port
                )
                stage = "copy"

                async def copy(source, destination):
                    while data := await source.read(65536):
                        destination.write(data)
                        await destination.drain()
                    destination.close()

                await pump_both(copy(reader, upstream_writer), copy(upstream_reader, writer))
            except Exception as error:
                self.proxy_failure(stage, error)
                raise
            finally:
                await close_writers_preserving_error(
                    upstream_writer,
                    writer,
                    completed_downstream=writer if response_complete else None,
                    diagnostic_roles=((upstream_writer, "upstream"), (writer, "downstream")),
                    response_complete=response_complete,
                    observation=observation
                    if isinstance(observation, ResponseObservation)
                    else None,
                )

        self.proxy = await asyncio.start_server(
            lambda reader, writer: self.connections.start(reader, writer, forward),
            "127.0.0.1",
            0,
            ssl=self.server_context(),
        )
        self.bridge_port = self.proxy.sockets[0].getsockname()[1]

    def client(self, timeout=10.0):
        return httpx.AsyncClient(
            base_url=f"https://127.0.0.1:{self.bridge_port}",
            verify=self.client_context(),
            trust_env=False,
            timeout=timeout,
            auth=SignedControl(),
        )

    async def erase_lease(self, organization_id, user_id, account_id, generation):
        async with self.session_factory() as db, db.begin():
            owner = await whatsapp_bridge_owner.lock(db)
            await whatsapp_personal_cleanup.account_for_update(
                db, organization_id=organization_id, account_id=account_id
            )
            cleanup = await whatsapp_personal_cleanup.owner_cleanup(
                db, organization_id=organization_id, user_id=user_id, for_update=True
            )
            if (
                cleanup is None
                or cleanup.account_id != account_id
                or cleanup.generation != generation
            ):
                raise AssertionError("synthetic cleanup generation changed")
            operation = await whatsapp_cleanup_operation.create(
                db,
                cleanup_id=cleanup.id,
                account_id=account_id,
                generation=generation,
                owner_epoch=owner.epoch,
                kind="erase",
            )
            return operation.id, owner.epoch, cleanup.id

    async def close(self):
        import shutil
        import sys

        original = sys.exception()
        failures = []
        try:
            servers = [
                server for server in (self.backend_proxy, self.proxy, *self.one_shots) if server
            ]
            for server in servers:
                try:
                    server.close()
                except BaseException as error:
                    failures.append(error)
            # Let accepted requests finish while the synthetic backend is alive.
            # A bounded drain reports failures and leaves timed-out tasks owned;
            # close below still cancels any remainder and preserves its errors.
            # wait_closed may itself wait for those connections, so it follows
            # draining and cancellation, not merely the listener's close call.
            try:
                await self.connections.drain()
            except BaseException as error:
                failures.append(error)
            try:
                await self.connections.close()
            except BaseException as error:
                failures.append(error)
            for server in servers:
                try:
                    await asyncio.wait_for(server.wait_closed(), 2)
                except BaseException as error:
                    failures.append(error)
            if self.server is not None:
                self.server.should_exit = True
            if self.task is not None:
                try:
                    await asyncio.wait_for(self.task, 10)
                except BaseException as error:
                    failures.append(error)
        finally:
            # Only synthetic identities made by this fixture are removed.
            try:
                shutil.rmtree(self.directory)
            except BaseException as error:
                failures.append(error)
        if failures:
            errors = [original, *failures] if original is not None else failures
            group = BaseExceptionGroup("synthetic harness cleanup failed", errors)
            events = getattr(self, "events", None)
            if events is not None:
                events.note(group)
            raise group from None
