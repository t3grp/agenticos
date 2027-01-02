"""Computer Workspace pilot: the gate, the token, egress, audit, refusals.

The sidecar is mocked at the HTTP transport; what is proved here is the
governance T3OS owns - off by default, one organization at a time, no
credentials in the workspace, egress inside the operator ceiling, and an
audit entry for every exec. The Worker's own policy tests live in
`workers/computer-workspace/src/policy.test.ts`.
"""

import base64
import hashlib
import hmac
import json
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.agents.capabilities._registry import CapabilityBinding, CapabilityBuildContext
from app.agents.capabilities.computer_workspace import (
    ComputerWorkspace,
    ComputerWorkspaceConfig,
)
from app.agents.capabilities.computer_workspace import _toolset as toolset_module
from app.agents.capabilities.computer_workspace._toolset import ComputerWorkspaceToolset
from app.agents.deps import AgentDeps
from app.core.config import settings
from app.core.exceptions import AuthorizationError, BadRequestError, ValidationError
from app.services import computer_workspace as service_module
from app.services.computer_workspace import (
    ComputerWorkspaceService,
    WorkspaceActor,
    mint_token,
    payload_digest,
)

pytestmark = pytest.mark.anyio

ORG = uuid.uuid4()
OTHER_ORG = uuid.uuid4()
AGENT = uuid.uuid4()
THREAD = uuid.uuid4()
RUN = uuid.uuid4()
USER = uuid.uuid4()
SECRET = "test-shared-secret"


def _actor(**overrides: Any) -> WorkspaceActor:
    values: dict[str, Any] = {
        "organization_id": ORG,
        "agent_id": AGENT,
        "thread_id": THREAD,
        "run_id": RUN,
        "user_id": USER,
    }
    values.update(overrides)
    return WorkspaceActor(**values)


@pytest.fixture
def enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "COMPUTER_WORKSPACE_ENABLED", True)
    monkeypatch.setattr(settings, "COMPUTER_WORKSPACE_ORGANIZATION_IDS", [ORG])
    monkeypatch.setattr(settings, "COMPUTER_WORKSPACE_SIDECAR_URL", "https://sidecar.example")
    monkeypatch.setattr(settings, "COMPUTER_WORKSPACE_SHARED_SECRET", SecretStr(SECRET))
    monkeypatch.setattr(settings, "COMPUTER_WORKSPACE_EGRESS_ALLOWED_HOSTS", ["example.com"])


@pytest.fixture
def audits(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    recorded: list[dict[str, Any]] = []

    async def fake_record_audit(db: Any, **kwargs: Any) -> None:
        recorded.append(kwargs)

    monkeypatch.setattr(service_module, "record_audit", fake_record_audit)
    return recorded


def _service(handler: Any) -> ComputerWorkspaceService:
    return ComputerWorkspaceService(
        SimpleNamespace(),  # type: ignore[arg-type]
        transport=httpx.MockTransport(handler),
    )


def _ok(payload: dict[str, Any], seen: list[httpx.Request] | None = None) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json=payload)

    return handler


def test_config_defaults_off_and_builder_builds_nothing_when_off() -> None:
    from app.agents.capabilities import get

    assert ComputerWorkspaceConfig().level == "off"
    builder = get("computer_workspace").builder
    binding = CapabilityBinding(capability_id="computer_workspace")
    assert builder(CapabilityBuildContext(binding=binding, config=None)) is None
    assert (
        builder(
            CapabilityBuildContext(binding=binding, config=ComputerWorkspaceConfig(level="off"))
        )
        is None
    )
    built = builder(
        CapabilityBuildContext(binding=binding, config=ComputerWorkspaceConfig(level="write"))
    )
    assert isinstance(built, ComputerWorkspace)
    assert built.level == "write"


def test_instructions_teach_the_working_set_rule() -> None:
    text = ComputerWorkspace(level="write").get_instructions()
    assert "/workspace" in text
    assert "not memory" in text
    assert "Never write a credential" in text


def test_toolset_is_built_once_and_offers_every_declared_tool() -> None:
    capability = ComputerWorkspace(level="write")
    assert capability.get_toolset() is capability.get_toolset()
    assert set(capability.get_toolset().tools) == {
        "workspace_list_files",
        "workspace_read_file",
        "workspace_write_file",
        "workspace_exec",
        "workspace_usage",
    }


@pytest.mark.security
def test_exec_always_requires_approval() -> None:
    from app.agents.capabilities import get

    tools = {tool.id: tool for tool in get("computer_workspace").tools}
    assert tools["workspace_exec"].always_requires_approval is True
    assert tools["workspace_exec"].side_effecting is True
    assert tools["workspace_write_file"].side_effecting is True
    assert tools["workspace_list_files"].read_only is True


def test_mint_token_scopes_claims_and_signs_them() -> None:
    token = mint_token(
        _actor(),
        "write",
        secret=SECRET,
        now=1000,
        operation="exec",
        digest="abc123",
        egress=["example.com"],
        run_id="run-1",
    )
    payload, signature = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert claims == {
        "org": str(ORG),
        "agent": str(AGENT),
        "thread": str(THREAD),
        "level": "write",
        "exp": 1300,
        "op": "exec",
        "digest": "abc123",
        "egress": ["example.com"],
        "jti": "run-1",
    }
    expected = hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).digest()
    given = base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))
    assert hmac.compare_digest(expected, given)


def test_payload_digest_is_canonical_across_number_spellings() -> None:
    """Integral floats digest as ints, as the Worker's JSON spells them."""
    assert payload_digest("exec", {"input": {"n": 21.0, "xs": [1.5, True, None]}}) == (
        payload_digest("exec", {"input": {"xs": [1.5, True, None], "n": 21}})
    )


@pytest.mark.security
async def test_gate_refuses_off_read_only_disabled_and_other_organizations(
    enabled: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(_ok({}))
    with pytest.raises(AuthorizationError, match="not bound"):
        await service.list_files(_actor(), "off")
    with pytest.raises(AuthorizationError, match="read-only"):
        await service.write_file(_actor(), "read", path="/workspace/a.txt", content="x")
    with pytest.raises(AuthorizationError, match="not enabled for this organization"):
        await service.list_files(_actor(organization_id=OTHER_ORG), "read")
    monkeypatch.setattr(settings, "COMPUTER_WORKSPACE_ENABLED", False)
    with pytest.raises(AuthorizationError, match="not enabled on this deployment"):
        await service.list_files(_actor(), "read")
    monkeypatch.setattr(settings, "COMPUTER_WORKSPACE_ENABLED", True)
    monkeypatch.setattr(settings, "COMPUTER_WORKSPACE_SIDECAR_URL", "")
    with pytest.raises(AuthorizationError, match="sidecar is not configured"):
        await service.list_files(_actor(), "read")
    monkeypatch.setattr(settings, "COMPUTER_WORKSPACE_SIDECAR_URL", "https://sidecar.example")
    monkeypatch.setattr(settings, "COMPUTER_WORKSPACE_SHARED_SECRET", None)
    with pytest.raises(AuthorizationError, match="sidecar is not configured"):
        await service.list_files(_actor(), "read")
    monkeypatch.setattr(settings, "COMPUTER_WORKSPACE_SHARED_SECRET", SecretStr(""))
    with pytest.raises(AuthorizationError, match="sidecar is not configured"):
        await service.list_files(_actor(), "read")


async def test_reads_and_writes_reach_the_sidecar_with_a_scoped_token(enabled: None) -> None:
    seen: list[httpx.Request] = []
    service = _service(_ok({"entries": []}, seen))
    assert await service.list_files(_actor(), "read") == {"entries": []}
    request = seen[0]
    assert request.url.path == "/v1/workspace/files"
    assert request.url.params["path"] == "/workspace"
    assert request.headers["authorization"].startswith("Bearer ")

    service = _service(_ok({"path": "/workspace/a.txt", "content": "hi"}, seen))
    assert (await service.read_file(_actor(), "read", path="/workspace/a.txt"))["content"] == "hi"

    service = _service(_ok({"path": "/workspace/a.txt", "bytes": 2}, seen))
    written = await service.write_file(_actor(), "write", path="/workspace/a.txt", content="hi")
    assert written["bytes"] == 2
    assert json.loads(seen[-1].content) == {"path": "/workspace/a.txt", "content": "hi"}


@pytest.mark.security
async def test_paths_and_credentials_are_refused_before_the_sidecar(enabled: None) -> None:
    service = _service(_ok({}))
    for path in ("/etc/passwd", "/workspace/../secret", "/workspace2/x", "/workspace\\x"):
        with pytest.raises(ValidationError, match="under /workspace"):
            await service.read_file(_actor(), "read", path=path)
    with pytest.raises(ValidationError, match="credential"):
        await service.write_file(
            _actor(),
            "write",
            path="/workspace/a.txt",
            content="api_key=sk-1234567890abcdefghij1234567890",
        )
    with pytest.raises(ValidationError, match="too large"):
        await service.write_file(_actor(), "write", path="/workspace/a.txt", content="x" * 100_001)


async def test_usage_reports_counters_with_an_unpriced_cost(enabled: None) -> None:
    service = _service(_ok({"exec_count": 3, "bytes_written": 10, "last_exec_at": None}))
    report = await service.usage(_actor(), "read")
    assert report["exec_count"] == 3
    assert report["cost_estimate_usd"] is None
    assert report["container_enabled"] is False


async def test_exec_runs_codemode_and_audits_it(
    enabled: None, audits: list[dict[str, Any]]
) -> None:
    seen: list[httpx.Request] = []
    service = _service(
        _ok(
            {
                "backend": "codemode",
                "status": "completed",
                "exit_code": 0,
                "stdout": "",
                "stderr": "",
                "value": 42,
                "egress_allowlist": ["example.com"],
            },
            seen,
        )
    )
    result = await service.exec(
        _actor(),
        "write",
        source="export default (input) => input.n * 2;",
        module_input={"n": 21},
        egress_hosts=["Example.COM", "example.com"],
    )
    assert result["value"] == 42
    sent = json.loads(seen[0].content)
    assert sent["backend"] == "codemode"
    assert sent["egress_allowlist"] == ["example.com"]
    assert len(audits) == 1
    entry = audits[0]
    assert entry["action"] == "computer_workspace.exec"
    assert entry["organization_id"] == ORG
    assert entry["actor_user_id"] == USER
    details = entry["details"]
    assert details["status"] == "completed"
    assert details["exit_code"] == 0
    assert details["backend"] == "codemode"
    assert details["egress_allowlist"] == ["example.com"]
    assert details["cost_estimate_usd"] is None
    assert (
        details["command_sha256"]
        == hashlib.sha256(b"export default (input) => input.n * 2;").hexdigest()
    )
    assert "export default" in details["command_summary"]


@pytest.mark.security
async def test_exec_refusals_are_audited_too(enabled: None, audits: list[dict[str, Any]]) -> None:
    service = _service(_ok({}))
    with pytest.raises(AuthorizationError, match="not in the operator's allowlist"):
        await service.exec(
            _actor(), "write", source="export default () => 1;", egress_hosts=["evil.example"]
        )
    with pytest.raises(ValidationError, match="bare host names"):
        await service.exec(
            _actor(), "write", source="export default () => 1;", egress_hosts=["https://x.example"]
        )
    with pytest.raises(ValidationError, match="credential"):
        await service.exec(
            _actor(),
            "write",
            source="export default () => 'ghp_1234567890abcdefghij1234567890';",
        )
    with pytest.raises(ValidationError, match="too large"):
        await service.exec(_actor(), "write", source="x" * 100_001)
    with pytest.raises(ValidationError, match="credential"):
        await service.exec(
            _actor(),
            "write",
            source="export default (input) => input;",
            module_input={"token": "Bearer abcdefghij1234567890"},
        )
    assert [entry["details"]["status"] for entry in audits] == ["refused"] * 5
    assert all(entry["details"]["exit_code"] is None for entry in audits)


async def test_sidecar_failures_surface_and_still_audit(
    enabled: None, audits: list[dict[str, Any]]
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": "egress denied"})

    with pytest.raises(BadRequestError, match="egress denied"):
        await _service(refuse).exec(_actor(), "write", source="export default () => 1;")
    assert audits[-1]["details"]["status"] == "refused"

    def garbled(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="not json")

    with pytest.raises(BadRequestError, match="workspace call failed"):
        await _service(garbled).list_files(_actor(), "read")

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(BadRequestError, match="could not be reached"):
        await _service(down).exec(_actor(), "write", source="export default () => 1;")
    assert audits[-1]["details"]["status"] == "refused"


async def test_exec_without_a_value_or_exit_code_audits_what_it_has(
    enabled: None, audits: list[dict[str, Any]]
) -> None:
    service = _service(_ok({"status": "failed", "stdout": "", "stderr": "boom"}))
    result = await service.exec(_actor(), "write", source="  ")
    assert result["status"] == "failed"
    assert audits[0]["details"]["command_summary"] == ""
    assert audits[0]["details"]["exit_code"] is None
    assert audits[0]["details"]["run_id"] == str(RUN)


def _ctx(deps: AgentDeps) -> Any:
    return SimpleNamespace(deps=deps, last_attempt=True)


def _deps(**overrides: Any) -> AgentDeps:
    values: dict[str, Any] = {
        "organization_id": ORG,
        "agent_id": AGENT,
        "conversation_id": THREAD,
        "run_id": RUN,
        "run_person": USER,
    }
    values.update(overrides)
    return AgentDeps(**values)


@pytest.mark.security
async def test_tools_refuse_a_run_without_an_organization_or_agent() -> None:
    toolset = ComputerWorkspaceToolset(level="write")
    for deps in (
        _deps(organization_id=None),
        _deps(agent_id=None),
        _deps(impersonated=True),
        _deps(conversation_id=None),
    ):
        assert "running in an organization" in await toolset.workspace_list_files(_ctx(deps))
        assert "running in an organization" in await toolset.workspace_read_file(
            _ctx(deps), path="/workspace/a.txt"
        )
        assert "running in an organization" in await toolset.workspace_write_file(
            _ctx(deps), path="/workspace/a.txt", content="x"
        )
        assert "running in an organization" in await toolset.workspace_exec(
            _ctx(deps), source="export default () => 1;"
        )
        assert "running in an organization" in await toolset.workspace_usage(_ctx(deps))


async def test_tools_answer_with_json_or_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def fake_db() -> Any:
        yield SimpleNamespace()

    monkeypatch.setattr(toolset_module, "get_db_context", fake_db)

    class FakeService:
        def __init__(self, db: Any) -> None:
            self.db = db

        async def list_files(self, actor: WorkspaceActor, level: str, *, path: str) -> Any:
            assert actor.thread_id == THREAD
            assert actor.user_id == USER
            return {"path": path, "entries": []}

        async def read_file(self, actor: WorkspaceActor, level: str, *, path: str) -> Any:
            raise AuthorizationError(message="Computer workspaces are not enabled.")

        async def write_file(
            self, actor: WorkspaceActor, level: str, *, path: str, content: str
        ) -> Any:
            return {"path": path, "bytes": len(content)}

        async def exec(self, actor: WorkspaceActor, level: str, **kwargs: Any) -> Any:
            return {"exit_code": 0, "value": kwargs["module_input"]}

        async def usage(self, actor: WorkspaceActor, level: str) -> Any:
            assert actor.thread_id == THREAD
            assert actor.user_id is None
            return {"exec_count": 1}

    monkeypatch.setattr(toolset_module, "ComputerWorkspaceService", FakeService)
    toolset = ComputerWorkspaceToolset(level="write")
    assert json.loads(await toolset.workspace_list_files(_ctx(_deps())))["entries"] == []
    refusal = await toolset.workspace_read_file(_ctx(_deps()), path="/workspace/a.txt")
    assert "not enabled" in refusal
    assert "another way in" in refusal
    written = await toolset.workspace_write_file(
        _ctx(_deps()), path="/workspace/a.txt", content="hi"
    )
    assert json.loads(written)["bytes"] == 2
    ran = await toolset.workspace_exec(_ctx(_deps()), source="s", module_input=7)
    assert json.loads(ran)["value"] == 7
    usage = await toolset.workspace_usage(_ctx(_deps(run_person=None)))
    assert json.loads(usage)["exec_count"] == 1
