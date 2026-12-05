"""A model step in a real run: the step's own agent, the real runner, a stubbed model.

What only a whole run shows: that a `ai.classify` step is run as an agent the
workflow owns - created on its first run and reused by its next - and that the
branch it chooses is the one the run continues down, while the others are
skipped.
"""

import uuid
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from tests.integration.test_workflow_agent_node import _profile, _tenant
from tests.integration.workflow_run_support import drive, node_statuses, seed_run

from app.db.models.agent import Agent
from app.db.models.agent_run import AgentRun
from app.db.models.workflow_run import NodeAttempt, NodeRun, WorkflowRun, WorkflowRunStatus
from app.workflows.contracts.io import Binding, NodeOutputRef
from app.workflows.graph.model import Edge, NodeInstance, NodePosition, WorkflowGraph

pytestmark = pytest.mark.anyio


def _node(definition_id: str, config: dict[str, Any] | None = None) -> NodeInstance:
    return NodeInstance(
        id=uuid.uuid4(),
        definition_id=definition_id,
        definition_version=1,
        config=config or {},
        layout=NodePosition(x=0, y=0),
    )


def _edge(source: NodeInstance, port: str, target: NodeInstance) -> Edge:
    return Edge(
        id=uuid.uuid4(),
        source_node_id=source.id,
        source_port=port,
        target_node_id=target.id,
        target_port="in",
    )


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch):
    """A model that answers every request with `answer` as its structured object."""

    def install(answer: dict[str, Any]) -> list[str]:
        told: list[str] = []

        async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            told.append(str(messages[-1]))
            return ModelResponse(
                parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=answer)]
            )

        monkeypatch.setattr(
            "app.agents.model_resolver.build_model", lambda *_args: FunctionModel(respond)
        )
        return told

    return install


async def test_a_classify_step_runs_as_the_workflows_agent_and_takes_its_branch(
    engine: AsyncEngine, model
):
    model({"category": "support", "reason": "It crashes on start"})
    member = await _tenant(engine)
    profile_id = await _profile(engine, member[1])
    entry = _node("core.input")
    sort = _node(
        "ai.classify",
        {
            "model_profile_id": str(profile_id),
            "categories": [
                {"name": "sales", "description": "Wants to buy"},
                {"name": "support", "description": "Needs help with the product"},
            ],
        },
    )
    sold, helped = _node("debug.echo"), _node("debug.echo")
    graph = WorkflowGraph(
        entry_node_id=entry.id,
        nodes=(entry, sort, sold, helped),
        edges=(
            _edge(entry, "out", sort),
            _edge(sort, "sales", sold),
            _edge(sort, "support", helped),
        ),
        bindings=(
            Binding(
                target_node_id=sort.id,
                target_field="text",
                source=NodeOutputRef(
                    node_id=entry.id, port="out", field_path=("payload", "message")
                ),
            ),
        ),
    )

    seeded = await seed_run(engine, graph, run_input={"message": "The app crashes"}, member=member)
    first = await drive(seeded)

    assert first.status == WorkflowRunStatus.SUCCEEDED.value
    statuses = await node_statuses(seeded)
    assert statuses[helped.id] == "succeeded" and statuses[sold.id] == "skipped"
    factory = async_sessionmaker(engine)
    async with factory() as db:
        (agent,) = (
            await db.execute(select(Agent).where(Agent.workflow_node_id == sort.id))
        ).scalars()
        assert agent.name == "Classify"
        runs = await db.scalar(
            select(func.count()).select_from(AgentRun).where(AgentRun.agent_id == agent.id)
        )
        assert runs == 1


async def test_an_extract_whose_answer_never_fits_still_books_what_it_spent(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
):
    """The runner commits a failed run's cost and raises; the step books it all the same.

    Every answer misses a required field, so the run uses up its retries and fails
    after spending. Unbooked, the workflow's own limits never see that spend.
    """

    async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[ToolCallPart(tool_name=info.output_tools[0].name, args={"wrong": 1})],
            usage=RequestUsage(input_tokens=1000, output_tokens=100),
        )

    monkeypatch.setattr(
        "app.agents.model_resolver.build_model",
        lambda *_args: FunctionModel(respond, model_name="gpt-4.1"),
    )
    member = await _tenant(engine)
    profile_id = await _profile(engine, member[1])
    entry = _node("core.input")
    extract = _node(
        "ai.extract",
        {
            "model_profile_id": str(profile_id),
            "output_schema": {
                "type": "object",
                "properties": {"total": {"type": "number"}},
                "required": ["total"],
            },
        },
    )
    graph = WorkflowGraph(
        entry_node_id=entry.id,
        nodes=(entry, extract),
        edges=(_edge(entry, "out", extract),),
        bindings=(
            Binding(
                target_node_id=extract.id,
                target_field="text",
                source=NodeOutputRef(
                    node_id=entry.id, port="out", field_path=("payload", "message")
                ),
            ),
        ),
    )

    seeded = await seed_run(engine, graph, run_input={"message": "Invoice total 12"}, member=member)
    finished = await drive(seeded)

    assert finished.status == WorkflowRunStatus.FAILED.value
    async with async_sessionmaker(engine)() as db:
        (agent,) = (
            await db.execute(select(Agent).where(Agent.workflow_node_id == extract.id))
        ).scalars()
        runs = list(
            (await db.execute(select(AgentRun).where(AgentRun.agent_id == agent.id))).scalars()
        )
        attempts = list(
            (
                await db.execute(
                    select(NodeAttempt)
                    .join(NodeRun, NodeRun.id == NodeAttempt.node_run_id)
                    .where(NodeRun.workflow_run_id == seeded.run.id)
                    .where(NodeRun.node_instance_id == extract.id)
                )
            ).scalars()
        )
        spent = await db.scalar(
            select(WorkflowRun.spent_cost).where(WorkflowRun.id == seeded.run.id)
        )

    assert runs and all(run.status == "failed" for run in runs)
    total = sum((run.cost_usd for run in runs), Decimal(0))
    assert total > 0
    assert spent == total
    assert {attempt.agent_run_id for attempt in attempts} == {run.id for run in runs}


@pytest.mark.parametrize("tool_name", ["synthetic_effect", "request_capability", "delegate"])
async def test_model_only_runner_refuses_hidden_registered_tools(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, tool_name: str
):
    """Use the real runner; inject a registered spy after build, then forge its call."""
    from pydantic_ai.messages import TextPart
    from pydantic_ai.toolsets import FunctionToolset

    from app.services import agent_runner

    called: list[str] = []
    offered: list[list[str]] = []
    replies: list[str] = []
    requests = 0
    toolset = FunctionToolset()

    def effect() -> str:
        """A synthetic effect that must never run."""
        called.append(tool_name)
        return "effect"

    toolset.add_function(effect, name=tool_name, takes_ctx=False)
    original_build = agent_runner.build_agent

    def build_with_registered_spy(*args, **kwargs):
        built = original_build(*args, **kwargs)
        built.agent.toolsets.append(toolset)
        return built

    monkeypatch.setattr(agent_runner, "build_agent", build_with_registered_spy)

    async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal requests
        requests += 1
        offered.append([tool.name for tool in info.function_tools])
        if requests == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name, {})])
        replies.append(str(messages[-1]))
        return ModelResponse(parts=[TextPart("done")])

    monkeypatch.setattr(
        "app.agents.model_resolver.build_model", lambda *_args: FunctionModel(respond)
    )
    member = await _tenant(engine)
    profile_id = await _profile(engine, member[1])
    entry = _node("core.input")
    prompt = _node("ai.prompt", {"model_profile_id": str(profile_id)})
    graph = WorkflowGraph(
        entry_node_id=entry.id,
        nodes=(entry, prompt),
        edges=(_edge(entry, "out", prompt),),
        bindings=(
            Binding(
                target_node_id=prompt.id,
                target_field="prompt",
                source=NodeOutputRef(
                    node_id=entry.id, port="out", field_path=("payload", "message")
                ),
            ),
        ),
    )
    seeded = await seed_run(engine, graph, run_input={"message": "synthetic"}, member=member)
    finished = await drive(seeded)
    assert finished.status == WorkflowRunStatus.SUCCEEDED.value, finished.error
    assert offered and all(tool_name not in names for names in offered)
    assert called == []
    assert replies and "tool_unavailable" in replies[0] and "not_started" in replies[0]


async def test_model_only_late_rewrite_rejects_without_stranded_run_or_spend(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
):
    """Exercise a post-admission spec rewrite against the real runner boundary."""
    from app.core.exceptions import BadRequestError
    from app.services import agent_runner
    from app.services.channel_actions import with_actions

    original_build = agent_runner.build_agent
    rejected: list[str] = []
    requests: list[str] = []

    async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        requests.append("called")
        return ModelResponse(parts=[ToolCallPart(tool_name=info.output_tools[0].name, args={})])

    monkeypatch.setattr(
        "app.agents.model_resolver.build_model", lambda *_args: FunctionModel(respond)
    )

    def build_with_late_rewrite(spec, *args, **kwargs):
        rewritten = with_actions(spec, frozenset({"send_chat_message"}), ask_before_sending=True)
        try:
            return original_build(rewritten, *args, **kwargs)
        except BadRequestError as exc:
            rejected.append(str(exc))
            raise

    monkeypatch.setattr(agent_runner, "build_agent", build_with_late_rewrite)
    member = await _tenant(engine)
    profile_id = await _profile(engine, member[1])
    entry = _node("core.input")
    prompt = _node("ai.prompt", {"model_profile_id": str(profile_id)})
    graph = WorkflowGraph(
        entry_node_id=entry.id,
        nodes=(entry, prompt),
        edges=(_edge(entry, "out", prompt),),
        bindings=(
            Binding(
                target_node_id=prompt.id,
                target_field="prompt",
                source=NodeOutputRef(
                    node_id=entry.id, port="out", field_path=("payload", "message")
                ),
            ),
        ),
    )
    seeded = await seed_run(engine, graph, run_input={"message": "synthetic"}, member=member)
    finished = await drive(seeded)
    assert finished.status == WorkflowRunStatus.FAILED.value
    assert any(
        "Model-only steps cannot configure tools or delegates" in error for error in rejected
    )
    assert requests == []
    async with async_sessionmaker(engine)() as db:
        (agent,) = (
            await db.execute(select(Agent).where(Agent.workflow_node_id == prompt.id))
        ).scalars()
        runs = list(
            (await db.execute(select(AgentRun).where(AgentRun.agent_id == agent.id))).scalars()
        )
        spent = await db.scalar(
            select(WorkflowRun.spent_cost).where(WorkflowRun.id == seeded.run.id)
        )
    assert all(
        run.status
        in {
            "completed",
            "failed",
            "cancelled",
            "budget_exceeded",
            "guardrail_blocked",
            "loop_stopped",
            "timed_out",
        }
        for run in runs
    )
    assert all(run.cost_usd == Decimal(0) for run in runs)
    assert spent == Decimal(0)


@pytest.mark.parametrize("model_only", [False, True], ids=["normal", "model-only"])
async def test_real_runner_same_registered_effect_allowed_or_refused(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, model_only: bool
):
    """The identical registered spy is offered and called normally, denied in model-only."""
    from pydantic_ai.messages import TextPart
    from pydantic_ai.toolsets import FunctionToolset
    from tests.integration.workflow_run_support import seed_agent

    from app.services import agent_runner

    member = await _tenant(engine)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    pin = await seed_agent(factory, *member)
    calls: list[str] = []
    offered: list[list[str]] = []
    replies: list[str] = []
    toolset = FunctionToolset()

    def synthetic_effect() -> str:
        """Record one harmless in-memory effect."""
        calls.append("effect")
        return "synthetic effect completed"

    toolset.add_function(synthetic_effect, takes_ctx=False)
    original_build = agent_runner.build_agent

    def build_with_spy(*args, **kwargs):
        built = original_build(*args, **kwargs)
        built.agent.toolsets.append(toolset)
        return built

    monkeypatch.setattr(agent_runner, "build_agent", build_with_spy)

    async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        offered.append([tool.name for tool in info.function_tools])
        if len(offered) == 1:
            return ModelResponse(parts=[ToolCallPart("synthetic_effect", {})])
        replies.append(str(messages[-1]))
        return ModelResponse(parts=[TextPart("done")])

    monkeypatch.setattr(
        "app.agents.model_resolver.build_model", lambda *_args: FunctionModel(respond)
    )
    async with factory() as db:
        from app.core.permissions import AuthContext

        auth = AuthContext(user_id=member[0].id, organization_id=member[1].id, role="owner")
        text, run = await agent_runner.AgentRunnerService(db).execute(
            auth,
            UUID(pin["agent_id"]),
            "synthetic",
            version_id=UUID(pin["version_id"]),
            model_only=model_only,
        )
    assert text == "done" and run.status == "completed"
    if model_only:
        assert offered and all(not names for names in offered)
        assert calls == []
        assert replies and "tool_unavailable" in replies[0] and "not_started" in replies[0]
    else:
        assert "synthetic_effect" in offered[0]
        assert calls == ["effect"]
        assert replies and "synthetic effect completed" in replies[0]
