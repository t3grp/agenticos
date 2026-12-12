"""boat.dev sandboxes on the connection's own key, noEnv, never replaced silently.

Every boat call is mocked at the HTTP transport: no live account, key or
request to boat is involved, and the shapes are the ones its published API
reference documents (https://docs.boat.dev/api/v1).
"""

import base64
import json
from collections.abc import Callable
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from pydantic_ai.workspaces import WorkspaceRef, WorkspaceTimeoutError, WorkspaceUnavailableError

from app.agents.capabilities.sandbox import _boat as module
from app.core.exceptions import BadRequestError
from app.db.models.sandbox_connection import SandboxConnection
from app.services.sandbox_connection import ResolvedConnection, SandboxConnectionService
from app.services.sandbox_workspace import SandboxWorkspaceService

pytestmark = pytest.mark.anyio

SANDBOX_ID = "bx_23456789"


class _Boat:
    """A boat API stand-in that records requests and answers from a script."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []

        def record(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return handler(request)

        self.transport = httpx.MockTransport(record)

    def bodies(self) -> list[dict[str, object]]:
        return [json.loads(request.content) if request.content else {} for request in self.requests]


def _sandbox(state: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={"ok": True, "type": "sandbox.info", "sandbox": {"id": SANDBOX_ID, "state": state}},
    )


def _created() -> httpx.Response:
    return httpx.Response(
        202,
        json={
            "ok": True,
            "type": "sandbox.created",
            "status": "provisioning",
            "sandbox": {"id": SANDBOX_ID, "state": "provisioning"},
        },
    )


def provider(boat: _Boat, machine_type: str | None = None) -> module.BoatWorkspace:
    return module.BoatWorkspace(
        api_key=SecretStr("tenant-key"), machine_type=machine_type, transport=boat.transport
    )


def backend(boat: _Boat, ref: WorkspaceRef | None = None) -> module.BoatBackend:
    made = provider(boat).backend(ref)
    made._poll_seconds = 0
    return made


@pytest.mark.security
async def test_create_uses_the_connections_key_no_env_and_an_idempotency_key() -> None:
    states = iter(["provisioning", "ready"])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/sandboxes"):
            return _created()
        if request.method == "GET":
            return _sandbox(next(states))
        return httpx.Response(
            200,
            json={
                "ok": True,
                "type": "command.finished",
                "success": True,
                "exitCode": 0,
                "stdout": "hi\n",
                "stderr": "",
                "timedOut": False,
            },
        )

    boat = _Boat(handler)
    result = await backend(boat).run(["printf", "hi"], timeout=10)

    assert result.exit_code == 0 and result.stdout == "hi\n"
    create = boat.requests[0]
    assert create.headers["Authorization"] == "Bearer tenant-key"
    assert create.headers["Idempotency-Key"]
    body = boat.bodies()[0]
    assert body["noEnv"] is True
    assert str(body["name"]).startswith("agenticos-")
    command = boat.bodies()[-1]
    assert command == {"command": "printf hi", "timeoutSeconds": 10}


async def test_a_lost_create_reply_retries_with_the_same_idempotency_key() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        if request.method == "POST":
            attempts += 1
            if attempts == 1:
                return httpx.Response(
                    409,
                    json={"ok": False, "type": "sandbox.error", "code": "idempotency_in_progress"},
                )
            return _created()
        return _sandbox("ready")

    boat = _Boat(handler)
    made = backend(boat)
    await made.run("true", shell=True)

    keys = [
        request.headers["Idempotency-Key"]
        for request in boat.requests
        if request.method == "POST"
    ]
    assert len(keys) == 2 and keys[0] == keys[1]
    assert made.ref == WorkspaceRef(provider="boat", id=SANDBOX_ID)


async def test_a_stopped_sandbox_is_resumed_not_replaced() -> None:
    states = iter(["archived", "provisioning", "ready"])
    resumed: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/resume"):
            resumed.append(json.loads(request.content))
            return httpx.Response(202, json={"ok": True, "type": "sandbox.resuming"})
        if request.url.path.endswith("/commands"):
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "type": "command.finished",
                    "success": True,
                    "exitCode": 3,
                    "stdout": "",
                    "stderr": "no",
                    "timedOut": False,
                },
            )
        return _sandbox(next(states))

    boat = _Boat(handler)
    made = backend(boat, WorkspaceRef(provider="boat", id=SANDBOX_ID))
    result = await made.run("false", shell=True)

    assert result.exit_code == 3 and result.stderr == "no"
    assert resumed == [{"noEnv": True}]
    assert not any(
        request.method == "POST" and request.url.path.endswith("/sandboxes")
        for request in boat.requests
    )


async def test_a_missing_sandbox_is_refused_without_a_replacement() -> None:
    boat = _Boat(
        lambda request: httpx.Response(
            404, json={"ok": False, "type": "sandbox.error", "code": "not_found"}
        )
    )
    made = backend(boat, WorkspaceRef(provider="boat", id=SANDBOX_ID))

    with pytest.raises(WorkspaceUnavailableError, match="No replacement"):
        await made.run("true", shell=True)
    assert [request.method for request in boat.requests] == ["GET"]


@pytest.mark.security
async def test_a_refused_key_names_the_connection_not_the_environment() -> None:
    boat = _Boat(
        lambda request: httpx.Response(
            401, json={"ok": False, "type": "sandbox.error", "code": "unauthorized"}
        )
    )

    with pytest.raises(WorkspaceUnavailableError, match="refused this organization's key"):
        await backend(boat).run("true", shell=True)


async def test_files_round_trip_as_base64_and_listings_parse() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/files") and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "type": "file.read",
                    "success": True,
                    "path": "/home/user/notes/a.bin",
                    "encoding": "base64",
                    "size": 3,
                    "content": base64.b64encode(b"\x00\x01\x02").decode(),
                },
            )
        if path.endswith("/files") and request.method == "PUT":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "type": "file.written",
                    "success": True,
                    "path": "/home/user/notes/a.bin",
                    "encoding": "base64",
                    "size": 3,
                },
            )
        if path.endswith("/files/list"):
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "type": "file.list",
                    "path": "/home/user/notes",
                    "truncated": False,
                    "files": [
                        {
                            "name": "a.bin",
                            "path": "/home/user/notes/a.bin",
                            "isDir": False,
                            "isSymlink": False,
                            "size": 3,
                            "mode": "0644",
                            "modifiedAt": "2026-12-12T00:00:00Z",
                        }
                    ],
                },
            )
        return _sandbox("ready")

    boat = _Boat(handler)
    made = backend(boat, WorkspaceRef(provider="boat", id=SANDBOX_ID))

    await made.write_bytes("notes/a.bin", b"\x00\x01\x02")
    assert await made.read_bytes("notes/a.bin") == b"\x00\x01\x02"
    [entry] = await made.list_dir("notes")
    assert entry.name == "a.bin" and entry.size == 3 and not entry.is_dir
    write = next(body for body in boat.bodies() if body.get("encoding") == "base64")
    assert write["path"] == "/home/user/notes/a.bin"


async def test_a_timed_out_command_raises_the_workspace_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/commands"):
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "type": "command.finished",
                    "success": False,
                    "exitCode": None,
                    "stdout": "",
                    "stderr": "",
                    "timedOut": True,
                },
            )
        return _sandbox("ready")

    boat = _Boat(handler)
    made = backend(boat, WorkspaceRef(provider="boat", id=SANDBOX_ID))

    with pytest.raises(WorkspaceTimeoutError, match="timed out after 5s"):
        await made.run("sleep 9", shell=True, timeout=5)


async def test_destroy_confirms_with_the_id_and_tolerates_one_already_gone() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(
                202, json={"ok": True, "type": "deletion.operation", "operation": {"id": "bdop_x"}}
            )
        return httpx.Response(
            404, json={"ok": False, "type": "sandbox.error", "code": "not_found"}
        )

    boat = _Boat(handler)
    workspace = provider(boat)
    ref = WorkspaceRef(provider="boat", id=SANDBOX_ID)
    await workspace.destroy(ref)
    await workspace.destroy(ref)

    assert [request.headers["X-Ascii-Confirm-Delete"] for request in seen] == [
        SANDBOX_ID,
        SANDBOX_ID,
    ]


def test_an_empty_key_and_an_unknown_machine_type_are_refused() -> None:
    with pytest.raises(ValueError, match="needs its own API key"):
        module.BoatWorkspace(api_key=SecretStr("  "))
    with pytest.raises(ValueError, match="machine type"):
        module.BoatWorkspace(api_key=SecretStr("tenant-key"), machine_type="huge")


def test_the_selected_connection_owns_its_machine_type() -> None:
    row = SandboxConnection(id=uuid4(), kind="boat", base_url=None, default_runtime="large")
    workspace = SandboxWorkspaceService._service_capability(
        ResolvedConnection(row=row, token="org-key"), "scope"
    )
    assert isinstance(workspace, module.BoatWorkspace)
    assert workspace.machine_type == "large"
    assert workspace.api_key == SecretStr("org-key")


@pytest.mark.parametrize(
    ("base_url", "runtime", "match"),
    [
        ("https://boat.example", None, "no address of its own"),
        (None, "desktop", "machine type"),
        (None, "workbench", "machine type"),
    ],
)
def test_a_boat_connection_shape_that_cannot_work_is_refused(
    base_url: str | None, runtime: str | None, match: str
) -> None:
    with pytest.raises(BadRequestError, match=match):
        SandboxConnectionService._check_shape(
            kind="boat", base_url=base_url, default_runtime=runtime
        )
    SandboxConnectionService._check_shape(kind="boat", base_url=None, default_runtime="small")
    SandboxConnectionService._check_shape(kind="boat", base_url=None, default_runtime=None)
