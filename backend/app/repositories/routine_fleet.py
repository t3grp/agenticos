"""Fleet-admin reads over an organization's routines (bot-team slice 2).

Every query is organization-scoped and, for the listing, narrowed by the same
agent-visibility predicate the org routine listing uses, so the fleet view can
never show a routine its caller could not already see on the Routines page.
Run facts come from `agent_runs.trigger_id` (the accounting the monthly
routine budget already reads); blocked-before-a-run facts come from
`trigger_attempts`. No prompt, provider error or credential is selected.
"""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import Scope
from app.db.models.agent import Agent
from app.db.models.agent_run import AgentRun, RunStatus
from app.db.models.agent_trigger import AgentTrigger, TriggerAttempt
from app.repositories.agent_trigger import visible_agent_where

_FAILED_RUN_STATUSES = (
    RunStatus.FAILED.value,
    RunStatus.TIMED_OUT.value,
    RunStatus.LOOP_STOPPED.value,
    RunStatus.GUARDRAIL_BLOCKED.value,
)


class RunStats(NamedTuple):
    cost_window_usd: Decimal
    spent_this_month: Decimal
    runs_window: int
    failed_runs_window: int
    last_run_status: str | None
    last_run_at: datetime | None


async def list_visible(
    db: AsyncSession,
    *,
    organization_id: UUID,
    user_id: UUID | None,
    view_scope: Scope,
    shared_ids: list[UUID],
) -> list[tuple[AgentTrigger, Agent]]:
    """Every non-one-shot routine the caller may see, each with its agent."""
    result = await db.execute(
        select(AgentTrigger, Agent)
        .join(Agent, Agent.id == AgentTrigger.agent_id)
        .where(
            AgentTrigger.organization_id == organization_id,
            AgentTrigger.one_shot.is_(False),
            *visible_agent_where(user_id=user_id, view_scope=view_scope, shared_ids=shared_ids),
        )
        .order_by(AgentTrigger.created_at.desc())
    )
    return [(trigger, agent) for trigger, agent in result.all()]


async def run_stats(
    db: AsyncSession,
    *,
    organization_id: UUID,
    trigger_ids: Sequence[UUID],
    window_start: datetime,
    month_start: datetime,
) -> dict[UUID, RunStats]:
    """Per-routine cost/run/failure totals for the window, month spend, last run.

    A routine with no run at all is absent; the caller defaults it. The last
    run is the newest by start time over all history, not only the window, so
    a stale routine still names when it last ran.
    """
    if not trigger_ids:
        return {}
    in_window = AgentRun.started_at >= window_start
    totals = await db.execute(
        select(
            AgentRun.trigger_id,
            func.coalesce(func.sum(case((in_window, AgentRun.cost_usd), else_=0)), 0),
            func.coalesce(
                func.sum(case((AgentRun.started_at >= month_start, AgentRun.cost_usd), else_=0)),
                0,
            ),
            func.count(case((in_window, AgentRun.id))),
            func.count(case((in_window & AgentRun.status.in_(_FAILED_RUN_STATUSES), AgentRun.id))),
        )
        .where(
            AgentRun.organization_id == organization_id,
            AgentRun.trigger_id.in_(list(trigger_ids)),
        )
        .group_by(AgentRun.trigger_id)
    )
    ranked = (
        select(
            AgentRun.trigger_id.label("trigger_id"),
            AgentRun.status.label("status"),
            AgentRun.started_at.label("started_at"),
            func.row_number()
            .over(
                partition_by=AgentRun.trigger_id,
                order_by=(AgentRun.started_at.desc().nullslast(), AgentRun.id.desc()),
            )
            .label("rank"),
        )
        .where(
            AgentRun.organization_id == organization_id,
            AgentRun.trigger_id.in_(list(trigger_ids)),
        )
        .subquery()
    )
    latest = await db.execute(
        select(ranked.c.trigger_id, ranked.c.status, ranked.c.started_at).where(ranked.c.rank == 1)
    )
    last = {row.trigger_id: (row.status, row.started_at) for row in latest.all()}
    return {
        trigger_id: RunStats(
            cost_window_usd=Decimal(cost_window),
            spent_this_month=Decimal(spent_month),
            runs_window=runs,
            failed_runs_window=failed,
            last_run_status=last[trigger_id][0],
            last_run_at=last[trigger_id][1],
        )
        for trigger_id, cost_window, spent_month, runs, failed in totals.all()
        if trigger_id is not None
    }


async def blocked_attempts(
    db: AsyncSession,
    *,
    organization_id: UUID,
    trigger_ids: Sequence[UUID],
    window_start: datetime,
) -> dict[UUID, int]:
    """Activations that stopped before a run existed, per routine, in the window.

    `skipped` (a check gate saying no) is the routine working, not a failure,
    so only `blocked` and `failed` attempts count.
    """
    if not trigger_ids:
        return {}
    result = await db.execute(
        select(TriggerAttempt.trigger_id, func.count())
        .where(
            TriggerAttempt.organization_id == organization_id,
            TriggerAttempt.trigger_id.in_(list(trigger_ids)),
            TriggerAttempt.occurred_at >= window_start,
            TriggerAttempt.status.in_(("blocked", "failed")),
        )
        .group_by(TriggerAttempt.trigger_id)
    )
    return dict(result.all())
