"""Refusing a paused agent's tool calls, checked fresh before each one (#219).

Pausing an agent refuses new runs at resolve time, but a run already in
flight resolved its spec before the pause and would otherwise keep calling
tools until it finished. This guard wraps tool execution - the same choke
point the approval gate wraps, for the same reason: enforcement a tool has
to remember is enforcement a new tool forgets - and re-reads the agent row
before every call, so a pause lands at the next tool call rather than the
next run.

The read is a fresh one on its own connection, never the run's session or
the resolved spec: the pause was committed by another request, and a
session that has been open since the run started may hold a snapshot - or
an identity map - from before it. `worker_session_maker` is pool-less for
exactly this shape of caller, so the check cannot wait on a pool the run
itself is holding a connection from.

A refusal is returned as the tool's result, not raised: it is bad news the
model should relay - "this agent is paused" - and a retry prompt or a
crash would invite it to look for a way around an operator's decision.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic_ai.capabilities import AbstractCapability, WrapToolExecuteHandler
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.tools import RunContext, ToolDefinition
from sqlalchemy import select

from app.agents.deps import AgentDeps

logger = logging.getLogger(__name__)

PauseCheck = Callable[[UUID, UUID], Awaitable[str | None]]
"""Answers why an agent is paused, or `None` when it is not.

Takes the organization and agent ids; the reason is the operator's words
when they gave any, else a plain statement that the agent is paused.
"""


async def paused_reason(organization_id: UUID, agent_id: UUID) -> str | None:
    """The pause on this agent, read fresh from the database, or `None`."""
    # Imported here, not at module scope: the factory imports this guard for
    # every agent it builds, including ones built where no database is
    # configured, and `app.db.session` builds its engines on import.
    from app.db.models.agent import Agent
    from app.db.session import worker_session_maker

    async with worker_session_maker() as db:
        row = (
            await db.execute(
                select(Agent.name, Agent.paused_at, Agent.pause_reason).where(
                    Agent.id == agent_id, Agent.organization_id == organization_id
                )
            )
        ).one_or_none()
    if row is None or row.paused_at is None:
        return None
    reason = f": {row.pause_reason}" if row.pause_reason else ""
    return f"Agent '{row.name}' is paused{reason}"


@dataclass
class AgentPauseGuard(AbstractCapability[AgentDeps]):
    """Stops a paused agent at its next tool call.

    Attached by the factory to every agent, regardless of its spec: a pause
    an agent could be configured out of would not be an operator's stop.
    A run with no agent row - an inline specialist, whose identity is its
    parent's - is checked as its parent, which is the agent an operator
    paused; a run with no agent id at all has nothing to pause.
    """

    check: PauseCheck = paused_reason
    """Where the fresh pause state comes from; tests answer from memory."""

    async def wrap_tool_execute(
        self,
        ctx: RunContext[AgentDeps],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        handler: WrapToolExecuteHandler,
    ) -> Any:
        organization_id = ctx.deps.organization_id
        agent_id = ctx.deps.agent_id
        if organization_id is not None and agent_id is not None:
            try:
                refusal = await self.check(organization_id, agent_id)
            except Exception:
                # Fail closed: this guard is a safety stop, and a check that
                # cannot answer must not wave the call through. The run's
                # other database work is failing too if the database is.
                logger.exception(
                    "agent_pause_check_failed",
                    extra={"agent_id": str(agent_id), "tool": call.tool_name},
                )
                return (
                    "This tool call was refused: whether this agent is paused "
                    "could not be checked. Tell the person the agent could not "
                    "act and to try again shortly."
                )
            if refusal is not None:
                return (
                    f"This tool call was refused. {refusal}. Do not call any "
                    "more tools; tell the person the agent is paused and that "
                    "an operator can resume it."
                )
        return await handler(args)
