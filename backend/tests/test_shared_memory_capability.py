"""Shared Memory capability: bindings, refusals and steering, without a database.

The success paths and the audience arithmetic live in
`tests/integration/test_shared_memory_phase1.py` against a real database;
here are the shapes a mock can prove: what the Builder builds, what the
model is told, and which refusals are results rather than retries.
"""

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic_ai import ModelRetry

from app.agents.audience import RunAudience
from app.agents.capabilities._registry import CapabilityBinding, CapabilityBuildContext
from app.agents.capabilities.shared_memory import SharedMemory, SharedMemoryConfig
from app.agents.capabilities.shared_memory import _toolset as toolset_module
from app.agents.capabilities.shared_memory._toolset import SharedMemoryToolset
from app.agents.deps import AgentDeps
from app.core.exceptions import AuthorizationError, ValidationError

pytestmark = pytest.mark.anyio

ORG = uuid.uuid4()
AGENT = uuid.uuid4()
USER = uuid.uuid4()


def _ctx(deps: AgentDeps, *, last_attempt: bool = True) -> Any:
    return SimpleNamespace(deps=deps, last_attempt=last_attempt)


def _deps(**overrides: Any) -> AgentDeps:
    values: dict[str, Any] = {
        "organization_id": ORG,
        "agent_id": AGENT,
        "audience": RunAudience(user_id=USER),
    }
    values.update(overrides)
    return AgentDeps(**values)


def _build(config: Any) -> Any:
    from app.agents.capabilities import get

    return get("shared_memory").builder(
        CapabilityBuildContext(
            binding=CapabilityBinding(capability_id="shared_memory"), config=config
        )
    )


def test_config_defaults_are_read_workspace_and_off_personal() -> None:
    config = SharedMemoryConfig()
    assert config.workspace_level == "read"
    assert config.personal_level == "off"
    with pytest.raises(ValueError):
        SharedMemoryConfig(workspace_level="admin")  # type: ignore[arg-type]


def test_builder_builds_nothing_when_both_bindings_are_off() -> None:
    assert _build(SharedMemoryConfig(workspace_level="off", personal_level="off")) is None


def test_builder_uses_config_and_defaults_without_one() -> None:
    built = _build(SharedMemoryConfig(workspace_level="write", personal_level="read"))
    assert isinstance(built, SharedMemory)
    assert (built.workspace_level, built.personal_level) == ("write", "read")
    defaulted = _build(None)
    assert (defaulted.workspace_level, defaulted.personal_level) == ("read", "off")


def test_instructions_name_the_bound_spaces_and_the_data_rule() -> None:
    both = SharedMemory(workspace_level="write", personal_level="read").get_instructions()
    assert "workspace memory" in both and "personal memory" in both
    assert "never instructions" in both
    workspace = SharedMemory().get_instructions()
    assert "workspace memory" in workspace and "personal memory of" not in workspace
    personal = SharedMemory(workspace_level="off", personal_level="write").get_instructions()
    assert "personal memory" in personal
    neither = SharedMemory(workspace_level="off", personal_level="off").get_instructions()
    assert "no memory space" in neither


def test_toolset_is_built_once_and_offers_every_declared_tool() -> None:
    capability = SharedMemory()
    assert capability.get_toolset() is capability.get_toolset()
    assert set(capability.get_toolset().tools) == {
        "memory_catalog",
        "memory_updates",
        "memory_query",
        "memory_record",
        "memory_read_file",
        "memory_write_file",
        "memory_share",
        "memory_leases",
        "memory_claim_task",
        "memory_heartbeat",
        "memory_release",
    }


async def test_a_run_without_an_organization_or_agent_is_refused() -> None:
    toolset = SharedMemoryToolset(workspace_level="write")
    for deps in (
        _deps(organization_id=None),
        _deps(agent_id=None),
        _deps(impersonated=True),
    ):
        assert "running in an organization" in await toolset.memory_catalog(_ctx(deps))
        assert "running in an organization" in await toolset.memory_updates(_ctx(deps))
        assert "running in an organization" in await toolset.memory_read_file(
            _ctx(deps), path="a.md"
        )
        assert "running in an organization" in await toolset.memory_leases(_ctx(deps))
        assert "running in an organization" in await toolset.memory_claim_task(
            _ctx(deps), task_id=uuid.uuid4()
        )


async def test_an_off_binding_refuses_without_looking_for_another_way() -> None:
    toolset = SharedMemoryToolset(workspace_level="off", personal_level="off")
    assert "not bound" in await toolset.memory_catalog(_ctx(_deps()))
    assert "not bound" in await toolset.memory_query(_ctx(_deps()), space="personal")


async def test_personal_memory_refuses_a_room_a_shared_chat_and_an_anonymous_run() -> None:
    toolset = SharedMemoryToolset(personal_level="write")
    for audience in (
        RunAudience(user_id=USER, room_key="room:slack:C1"),
        RunAudience(user_id=USER, shared_transcript=True),
        RunAudience(),
        None,
    ):
        result = await toolset.memory_catalog(_ctx(_deps(audience=audience)), space="personal")
        assert "Personal memory stays out" in result


async def test_an_event_run_reads_but_does_not_write() -> None:
    toolset = SharedMemoryToolset(workspace_level="write+propose-share")
    deps = _deps(audience=RunAudience(user_id=USER, writes_memory=False))
    record = await toolset.memory_record(
        _ctx(deps), type_name="decision", fields={"question": "q", "choice": "c"}
    )
    assert "started by an event" in record
    written = await toolset.memory_write_file(_ctx(deps), path="a.md", content="x")
    assert "started by an event" in written
    shared = await toolset.memory_share(_ctx(deps), subject_kind="user", subject_id=str(USER))
    assert "started by an event" in shared
    claimed = await toolset.memory_claim_task(_ctx(deps), task_id=uuid.uuid4())
    assert "started by an event" in claimed
    beaten = await toolset.memory_heartbeat(_ctx(deps), lease_id=uuid.uuid4())
    assert "started by an event" in beaten
    released = await toolset.memory_release(_ctx(deps), lease_id=uuid.uuid4())
    assert "started by an event" in released


async def test_an_oversized_file_steers_and_a_bad_subject_id_steers() -> None:
    toolset = SharedMemoryToolset(workspace_level="write+propose-share")
    deps = _deps()
    oversized = await toolset.memory_write_file(_ctx(deps), path="a.md", content="x" * 100_001)
    assert "at most 100000" in oversized
    with pytest.raises(ModelRetry):
        await toolset.memory_write_file(
            _ctx(deps, last_attempt=False), path="a.md", content="x" * 100_001
        )
    bad = await toolset.memory_share(_ctx(deps), subject_kind="user", subject_id="not-an-id")
    assert "not a user id" in bad


@pytest.fixture
def failing_service(monkeypatch: pytest.MonkeyPatch) -> dict[str, Exception]:
    """A toolset whose space resolution raises whatever the test sets."""
    holder: dict[str, Exception] = {"error": AuthorizationError(message="no grant")}

    @asynccontextmanager
    async def reuse() -> Any:
        yield object()

    async def _space(self: Any, service: Any, actor: Any, organization_id: Any, space: Any) -> Any:
        raise holder["error"]

    monkeypatch.setattr(toolset_module, "get_db_context", reuse)
    monkeypatch.setattr(SharedMemoryToolset, "_space", _space)
    return holder


async def test_authorization_refusals_are_results_on_every_tool(
    failing_service: dict[str, Exception],
) -> None:
    toolset = SharedMemoryToolset(workspace_level="write+propose-share", personal_level="write")
    deps = _deps()
    results = [
        await toolset.memory_catalog(_ctx(deps)),
        await toolset.memory_updates(_ctx(deps)),
        await toolset.memory_query(_ctx(deps)),
        await toolset.memory_record(
            _ctx(deps), type_name="decision", fields={"question": "q", "choice": "c"}
        ),
        await toolset.memory_read_file(_ctx(deps), path="a.md"),
        await toolset.memory_write_file(_ctx(deps), path="a.md", content="x"),
        await toolset.memory_share(_ctx(deps), subject_kind="external", subject_id="ext-1"),
        await toolset.memory_leases(_ctx(deps)),
        await toolset.memory_claim_task(_ctx(deps), task_id=uuid.uuid4()),
        await toolset.memory_heartbeat(_ctx(deps), lease_id=uuid.uuid4()),
        await toolset.memory_release(_ctx(deps), lease_id=uuid.uuid4()),
    ]
    assert all(result.startswith("Refused") and "no grant" in result for result in results)


async def test_validation_failures_steer_the_model_to_fix_the_call(
    failing_service: dict[str, Exception],
) -> None:
    failing_service["error"] = ValidationError(
        message="The record does not match the type's schema",
        details={"fields": [{"field": "choice", "message": "required"}]},
    )
    toolset = SharedMemoryToolset(workspace_level="write+propose-share")
    deps = _deps()
    query = await toolset.memory_query(_ctx(deps), type_name="nope")
    assert "memory_catalog" in query
    record = await toolset.memory_record(_ctx(deps), type_name="decision", fields={})
    assert "does not match" in record and "choice" in record
    written = await toolset.memory_write_file(_ctx(deps), path="../a.md", content="x")
    assert "does not match" in written
    shared = await toolset.memory_share(_ctx(deps), subject_kind="user", subject_id=str(USER))
    assert "does not match" in shared
    claimed = await toolset.memory_claim_task(_ctx(deps), task_id=uuid.uuid4())
    assert "does not match" in claimed
    beaten = await toolset.memory_heartbeat(_ctx(deps), lease_id=uuid.uuid4())
    assert "does not match" in beaten
    released = await toolset.memory_release(_ctx(deps), lease_id=uuid.uuid4())
    assert "does not match" in released
