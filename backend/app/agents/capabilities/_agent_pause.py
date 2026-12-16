"""Refuse tool calls for paused agents with a short per-run cache (#219).

Checks read committed state from a separate connection. A successful result is
cached for at most one second per run; failures are never cached and fail closed.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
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
    """Stops a paused agent after the short cache expires.

    Attached by the factory to every agent, regardless of its spec: a pause
    an agent could be configured out of would not be an operator's stop.
    A run with no agent row - an inline specialist, whose identity is its
    parent's - is checked as its parent, which is the agent an operator
    paused; a run with no agent id at all has nothing to pause.
    """

    check: PauseCheck = paused_reason
    """Where the fresh pause state comes from; tests answer from memory."""

    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)
    _cache: tuple[tuple[UUID, UUID, UUID], float, str | None] | None = field(
        default=None, init=False, repr=False
    )

    async def _reason(
        self, organization_id: UUID, agent_id: UUID, run_id: UUID | None
    ) -> str | None:
        if run_id is None:
            return await self.check(organization_id, agent_id)
        key = (organization_id, agent_id, run_id)
        async with self._lock:
            cached = self._cache
            if cached is not None and cached[0] == key and time.monotonic() < cached[1]:
                return cached[2]
            reason = await self.check(organization_id, agent_id)
            self._cache = (key, time.monotonic() + 1.0, reason)
            return reason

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
                refusal = await self._reason(organization_id, agent_id, ctx.deps.run_id)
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
