"""boat.dev sandboxes on an organization's own account (#229).

There is no harness backend for boat, so this module speaks its HTTP API
directly (https://docs.boat.dev/api/v1). What it adds over a plain client is
the account discipline the other cloud connections keep: every request carries
the connection's vault key, never a key from the process environment, and
every sandbox is created `noEnv`, so the account's environment secrets,
credential files and logins are never handed to an agent's sandbox. A sandbox
created without `noEnv` would inherit all of those.

Lifecycle mirrors boxd and OpenSandbox: a recorded sandbox id is reattached,
a stopped (`archived`) one is resumed, and a missing one is refused rather
than silently replaced with empty files. Creation sends an idempotency key
kept for the life of the backend, so a create whose reply was lost finds the
sandbox it made instead of billing a second one. Deletion is confirmed with
the sandbox id and accepted for background processing by boat; this module
does not wait for it to finish.
"""

import base64
import math
import posixpath
import shlex
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import anyio
import httpx
from pydantic import SecretStr
from pydantic_ai.workspaces import (
    CommandResult,
    FileEntry,
    WorkspaceCommand,
    WorkspaceRef,
    WorkspaceTimeoutError,
    WorkspaceUnavailableError,
)

PROVIDER = "boat"

API_BASE = "https://boat.dev/api/v1"
"""boat's one API address; a connection names no address of its own."""

WORKING_DIR = "/home/user"
"""The sandbox work directory boat resolves relative paths against."""

MACHINE_TYPES = ("small", "default", "large", "xlarge")
"""The machine sizes a create or resume may name; the connection's runtime."""

NAME_PREFIX = "agenticos-"
"""What a sandbox's name starts with, so an operator can tell this platform's
sandboxes apart in their boat console. A random suffix follows."""

READY_STATES = frozenset({"ready", "idle", "running"})
"""States in which a sandbox accepts commands and file operations."""

STARTING_STATES = frozenset({"init", "provisioning", "provisioned", "cloning"})
"""States a create or resume passes through before it accepts work."""

STOPPED_STATES = frozenset({"archived", "error"})
"""States a resume can bring back with the disk it had."""

CREATE_SECONDS = 300.0
"""How long creating or resuming may take before the run is told boat did not answer."""

POLL_SECONDS = 2.0
"""How often a starting sandbox is asked whether it is ready."""

REQUEST_SECONDS = 30.0
"""How long one control-plane or file request may take."""

COMMAND_GRACE_SECONDS = 90.0
"""What a command gets beyond its own timeout: boat holds a command sent to a
starting sandbox for up to 60 seconds, and the answer still has to travel back."""

MAX_COMMAND_SECONDS = 600
"""boat's ceiling for one synchronous command."""

REFUSED_KEY = "boat refused this organization's key. Check the sandbox connection's key."


def _code(payload: Mapping[str, object]) -> str:
    """The error code boat named, without its message or any other body text."""
    code = payload.get("code")
    return code if isinstance(code, str) and code else "unknown_error"


def _sandbox(payload: Mapping[str, object]) -> Mapping[str, object]:
    sandbox = payload.get("sandbox")
    return sandbox if isinstance(sandbox, Mapping) else {}


def _entry(value: Mapping[str, object]) -> FileEntry:
    size = value.get("size")
    is_dir = value.get("isDir") is True
    return FileEntry(
        name=str(value.get("name", "")),
        path=str(value.get("path", "")),
        is_dir=is_dir,
        size=None if is_dir or not isinstance(size, int) else size,
    )


def _absolute(path: str) -> str:
    """`path` as boat wants it: absolute, under the work directory or `/tmp`.

    Workspace paths are absolute under `WORKING_DIR` or relative to it. boat
    rejects anything canonicalizing elsewhere, so that refusal is made here,
    where it can name the path, rather than as a bare API error.
    """
    joined = path if path.startswith("/") else posixpath.join(WORKING_DIR, path)
    normalized = posixpath.normpath(joined)
    if normalized not in (WORKING_DIR, "/tmp") and not normalized.startswith(
        (WORKING_DIR + "/", "/tmp/")
    ):
        raise OSError(f"{path} is outside the boat sandbox's work directory")
    return normalized


class BoatBackend:
    """One boat sandbox as a workspace, created or reattached on first use."""

    def __init__(
        self,
        *,
        api_key: SecretStr,
        ref: WorkspaceRef | None = None,
        machine_type: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        poll_seconds: float = POLL_SECONDS,
        create_seconds: float = CREATE_SECONDS,
    ) -> None:
        self._api_key = api_key
        self._machine_type = machine_type
        self._transport = transport
        self._poll_seconds = poll_seconds
        self._create_seconds = create_seconds
        self._sandbox_id = ref.id if ref is not None else None
        self._ready = False
        self._lock = anyio.Lock()
        # Kept across retries, so a create whose reply was lost finds the
        # sandbox it made under this key instead of making another.
        self._idempotency_key = str(uuid.uuid4())
        self._create_name = f"{NAME_PREFIX}{uuid.uuid4().hex}"
        self._client: httpx.AsyncClient | None = None

    @property
    def ref(self) -> WorkspaceRef | None:
        """The recorded sandbox, once one exists; `None` before first use."""
        if self._sandbox_id is None:
            return None
        return WorkspaceRef(provider=PROVIDER, id=self._sandbox_id)

    async def aclose(self) -> None:
        """Release the HTTP client; the sandbox itself is untouched."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=API_BASE,
                headers={"Authorization": f"Bearer {self._api_key.get_secret_value()}"},
                transport=self._transport,
                timeout=REQUEST_SECONDS,
            )
        return self._client

    async def _raw(
        self,
        method: str,
        path: str,
        *,
        json: Mapping[str, object] | None = None,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = REQUEST_SECONDS,
    ) -> tuple[int, dict[str, object]]:
        """One request, as its status and JSON body; transport failures mapped.

        The body is returned rather than raised on so lifecycle callers can
        tell a refused key from a missing sandbox from a state conflict.
        Server message text never reaches an exception: only the error code.
        """
        try:
            response = await self._http().request(
                method, path, json=json, params=params, headers=headers, timeout=timeout
            )
        except httpx.TimeoutException as exc:
            raise WorkspaceUnavailableError("boat did not answer in time.") from exc
        except httpx.HTTPError as exc:
            raise WorkspaceUnavailableError(
                "boat could not be reached. Check the connection and try again."
            ) from exc
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        return response.status_code, payload if isinstance(payload, dict) else {}

    async def _call(
        self,
        method: str,
        path: str,
        *,
        json: Mapping[str, object] | None = None,
        params: Mapping[str, str] | None = None,
        timeout: float = REQUEST_SECONDS,
    ) -> dict[str, object]:
        """One request that must succeed, with boat's refusal as the workspace's."""
        status, payload = await self._raw(method, path, json=json, params=params, timeout=timeout)
        if status in (401, 403):
            raise WorkspaceUnavailableError(REFUSED_KEY)
        if status == 404:
            raise FileNotFoundError(path)
        if status >= 400 or payload.get("ok") is False:
            raise WorkspaceUnavailableError(
                f"boat could not complete this operation ({_code(payload)}). "
                "Check the sandbox connection; the existing workspace was not replaced."
            )
        return payload

    async def _sandbox_id_ready(self) -> str:
        """The sandbox id, created or reattached and accepting work.

        Raises:
            WorkspaceUnavailableError: The recorded sandbox is gone, cancelled
                or did not become ready. No replacement is created for a
                recorded id: its files are the workspace, and an empty one
                under the same scope would hide their loss.
        """
        async with self._lock:
            if self._sandbox_id is not None and self._ready:
                return self._sandbox_id
            if self._sandbox_id is None:
                await self._create()
            else:
                await self._attach(self._sandbox_id)
            self._ready = True
            assert self._sandbox_id is not None
            return self._sandbox_id

    async def _create(self) -> None:
        body: dict[str, object] = {"name": self._create_name, "noEnv": True}
        if self._machine_type is not None:
            body["type"] = self._machine_type
        deadline = anyio.current_time() + self._create_seconds
        while True:
            status, payload = await self._raw(
                "POST",
                "/sandboxes",
                json=body,
                headers={"Idempotency-Key": self._idempotency_key},
            )
            if status in (401, 403):
                raise WorkspaceUnavailableError(REFUSED_KEY)
            sandbox_id = _sandbox(payload).get("id")
            if status < 400 and isinstance(sandbox_id, str) and sandbox_id:
                self._sandbox_id = sandbox_id
                await self._wait_ready(sandbox_id, deadline)
                return
            # A lost reply, a 5xx, or a concurrent first attempt still being
            # minted: the same key and body return the same sandbox, so
            # retrying cannot bill a second one.
            retryable = status >= 500 or _code(payload) == "idempotency_in_progress"
            if not retryable or anyio.current_time() >= deadline:
                raise WorkspaceUnavailableError(
                    f"boat could not start a sandbox ({_code(payload)}). "
                    "Check the sandbox connection's key, plan and limits."
                )
            await anyio.sleep(self._poll_seconds)

    async def _attach(self, sandbox_id: str) -> None:
        deadline = anyio.current_time() + self._create_seconds
        resumed = False
        while True:
            status, payload = await self._raw("GET", f"/sandboxes/{sandbox_id}")
            if status in (401, 403):
                raise WorkspaceUnavailableError(REFUSED_KEY)
            if status == 404:
                raise WorkspaceUnavailableError(
                    "boat could not reconnect to the existing workspace; it no longer "
                    "exists on this account. No replacement or empty workspace was created."
                )
            if status >= 400:
                raise WorkspaceUnavailableError(
                    f"boat could not reconnect to the existing workspace ({_code(payload)}). "
                    "No replacement or empty workspace was created."
                )
            state = _sandbox(payload).get("state")
            if state in READY_STATES:
                return
            if state in STOPPED_STATES and not resumed:
                resumed = True
                await self._resume(sandbox_id)
            elif state == "archiving" or state in STARTING_STATES or state in STOPPED_STATES:
                pass  # stopping, starting, or a resume already sent: poll again
            else:
                raise WorkspaceUnavailableError(
                    "boat could not reconnect to the existing workspace; it is "
                    f"{state if isinstance(state, str) else 'in an unknown state'}. "
                    "No replacement or empty workspace was created."
                )
            if anyio.current_time() >= deadline:
                raise WorkspaceUnavailableError(
                    "boat did not make the existing workspace ready in time. "
                    "No replacement or empty workspace was created."
                )
            await anyio.sleep(self._poll_seconds)

    async def _resume(self, sandbox_id: str) -> None:
        body: dict[str, object] = {"noEnv": True}
        if self._machine_type is not None:
            body["type"] = self._machine_type
        status, payload = await self._raw("POST", f"/sandboxes/{sandbox_id}/resume", json=body)
        if status in (401, 403):
            raise WorkspaceUnavailableError(REFUSED_KEY)
        if status >= 400 and _code(payload) not in ("sandbox_resuming", "sandbox_stopping"):
            raise WorkspaceUnavailableError(
                f"boat could not resume the existing workspace ({_code(payload)}). "
                "Its disk may have expired; no replacement was created."
            )

    async def _wait_ready(self, sandbox_id: str, deadline: float) -> None:
        while True:
            status, payload = await self._raw("GET", f"/sandboxes/{sandbox_id}")
            state = _sandbox(payload).get("state")
            if status < 400 and state in READY_STATES:
                return
            if status in (401, 403):
                raise WorkspaceUnavailableError(REFUSED_KEY)
            if state == "cancelled" or status == 404:
                raise WorkspaceUnavailableError(
                    "boat could not start a sandbox; the create was cancelled."
                )
            if anyio.current_time() >= deadline:
                raise WorkspaceUnavailableError(
                    "boat did not start a sandbox in time. It may still exist on "
                    "the account under the name this connection gave it."
                )
            await anyio.sleep(self._poll_seconds)

    async def working_dir(self) -> str:
        return WORKING_DIR

    async def run(
        self,
        command: WorkspaceCommand,
        *,
        shell: bool = False,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
        cwd: str | None = None,
    ) -> CommandResult:
        if shell != isinstance(command, str):
            raise TypeError("A shell string requires shell=True; argv requires shell=False")
        line = command if isinstance(command, str) else shlex.join(command)
        seconds = MAX_COMMAND_SECONDS if timeout is None else timeout
        seconds = max(1, min(MAX_COMMAND_SECONDS, math.ceil(seconds)))
        body: dict[str, object] = {"command": line, "timeoutSeconds": seconds}
        if env:
            body["env"] = dict(env)
        if cwd is not None:
            absolute = _absolute(cwd)
            if absolute == WORKING_DIR:
                pass
            elif absolute.startswith(WORKING_DIR + "/"):
                body["cwd"] = absolute[len(WORKING_DIR) + 1 :]
            else:
                # boat's `cwd` is relative to the work directory only.
                body["command"] = f"cd {shlex.quote(absolute)} && {line}"
        sandbox_id = await self._sandbox_id_ready()
        try:
            payload = await self._call(
                "POST",
                f"/sandboxes/{sandbox_id}/commands",
                json=body,
                timeout=seconds + COMMAND_GRACE_SECONDS,
            )
        except FileNotFoundError:
            raise WorkspaceUnavailableError(
                "boat could not reconnect to the existing workspace. "
                "No replacement or empty workspace was created."
            ) from None
        if payload.get("timedOut") is True:
            raise WorkspaceTimeoutError(f"Command timed out after {seconds}s")
        exit_code = payload.get("exitCode")
        return CommandResult(
            exit_code=exit_code if isinstance(exit_code, int) else 1,
            stdout=str(payload.get("stdout", "")),
            stderr=str(payload.get("stderr", "")),
        )

    async def read_bytes(self, path: str) -> bytes:
        sandbox_id = await self._sandbox_id_ready()
        payload = await self._call(
            "GET",
            f"/sandboxes/{sandbox_id}/files",
            params={"path": _absolute(path), "encoding": "base64"},
        )
        try:
            return base64.b64decode(str(payload.get("content", "")), validate=True)
        except ValueError as exc:
            raise WorkspaceUnavailableError(
                "boat returned a file this platform could not decode."
            ) from exc

    async def write_bytes(self, path: str, data: bytes) -> None:
        sandbox_id = await self._sandbox_id_ready()
        absolute = _absolute(path)
        body: dict[str, object] = {
            "path": absolute,
            "content": base64.b64encode(data).decode(),
            "encoding": "base64",
        }
        status, payload = await self._raw("PUT", f"/sandboxes/{sandbox_id}/files", json=body)
        if status < 400 and payload.get("ok") is not False:
            return
        if status in (400, 404) and posixpath.dirname(absolute) not in ("", WORKING_DIR):
            # The parent may not exist yet; the folder endpoint creates it
            # and its own parents, then the write is tried once more.
            await self._call(
                "POST",
                f"/sandboxes/{sandbox_id}/files/folder",
                json={"path": posixpath.dirname(absolute)},
            )
            await self._call("PUT", f"/sandboxes/{sandbox_id}/files", json=body)
            return
        if status in (401, 403):
            raise WorkspaceUnavailableError(REFUSED_KEY)
        raise WorkspaceUnavailableError(
            f"boat could not write this file ({_code(payload)}). "
            "Check the sandbox connection; the existing workspace was not replaced."
        )

    async def stat(self, path: str) -> FileEntry:
        sandbox_id = await self._sandbox_id_ready()
        payload = await self._call(
            "GET",
            f"/sandboxes/{sandbox_id}/files/info",
            params={"path": _absolute(path)},
        )
        return _entry(payload)

    async def list_dir(self, path: str) -> Sequence[FileEntry]:
        sandbox_id = await self._sandbox_id_ready()
        payload = await self._call(
            "GET",
            f"/sandboxes/{sandbox_id}/files/list",
            params={"path": _absolute(path)},
        )
        files = payload.get("files")
        if not isinstance(files, list):
            return []
        return [_entry(item) for item in files if isinstance(item, Mapping)]

    async def make_dir(self, path: str) -> None:
        sandbox_id = await self._sandbox_id_ready()
        await self._call(
            "POST",
            f"/sandboxes/{sandbox_id}/files/folder",
            json={"path": _absolute(path)},
        )

    async def remove(self, path: str) -> None:
        sandbox_id = await self._sandbox_id_ready()
        await self._call(
            "DELETE",
            f"/sandboxes/{sandbox_id}/files",
            params={"path": _absolute(path), "recursive": "true"},
        )

    async def exists(self, path: str) -> bool:
        try:
            await self.stat(path)
        except FileNotFoundError:
            return False
        return True

    async def realpath(self, path: str) -> str:
        return _absolute(path)


@dataclass(frozen=True)
class BoatWorkspace:
    """What supplies boat sandboxes on one connection, as the boxd capability does."""

    api_key: SecretStr = field(repr=False)
    machine_type: str | None = None
    transport: httpx.AsyncBaseTransport | None = field(default=None, repr=False, compare=False)
    provider: str = PROVIDER

    def __post_init__(self) -> None:
        if not self.api_key.get_secret_value().strip():
            # An empty key must never become permission to look for a
            # deployment-wide credential; there is none to find.
            raise ValueError("A boat connection needs its own API key")
        if self.machine_type is not None and self.machine_type not in MACHINE_TYPES:
            raise ValueError(
                "A boat connection's runtime names a machine type: "
                + ", ".join(MACHINE_TYPES)
            )

    def backend(self, ref: WorkspaceRef | None) -> BoatBackend:
        """Attach to the sandbox `ref` names, or create one on first use."""
        return BoatBackend(
            api_key=self.api_key,
            ref=ref,
            machine_type=self.machine_type,
            transport=self.transport,
        )

    async def destroy(self, ref: WorkspaceRef) -> None:
        """Delete a sandbox by id; one already gone returns quietly.

        boat accepts the deletion for background processing once the
        confirmation header repeats the id, and it cannot be cancelled.
        """
        backend = BoatBackend(api_key=self.api_key, ref=ref, transport=self.transport)
        try:
            status, payload = await backend._raw(
                "DELETE",
                f"/sandboxes/{ref.id}",
                headers={"X-Ascii-Confirm-Delete": ref.id},
            )
            if status == 404:
                return
            if status in (401, 403):
                raise WorkspaceUnavailableError(REFUSED_KEY)
            if status >= 400:
                raise WorkspaceUnavailableError(
                    f"boat could not remove the workspace ({_code(payload)}). "
                    "Check this connection; inspect the account for any sandbox "
                    "still requiring cleanup."
                )
        finally:
            await backend.aclose()

    async def probe(self) -> None:
        """Check the key with one disposable sandbox, then remove it."""
        backend = self.backend(None)
        try:
            result = await backend.run(["sh", "-c", "printf agenticos-boat-ok"], timeout=30)
            if result.exit_code != 0 or result.stdout != "agenticos-boat-ok":
                raise WorkspaceUnavailableError(
                    "The boat sandbox cannot run the workspace shell check"
                )
        finally:
            try:
                ref = backend.ref
                if ref is not None:
                    await self.destroy(ref)
            finally:
                await backend.aclose()
