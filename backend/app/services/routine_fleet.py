"""Routine fleet admin: one triage view over an organization's routines, and
bulk pause/resume over a named set (bot-team slice 2, clean-room pattern).

The listing is grant-checked exactly like the org routine listing
(`agents:view` scope plus per-agent grants; no cross-organization rows), and
each row says whether this caller may manage it under the same
creator-or-`agents:edit` rule the write path enforces. Bulk actions delegate
each routine to `AgentTriggerService.update`, so every existing guard —
setup review, runs-as-creator, source admission, next-fire recomputation —
and its audit entry apply unchanged; a refusal on one routine neither rolls
back nor hides the others.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal, cast
from uuid import UUID

from pydantic import ValidationError as SpecValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.permissions import AuthContext, Perm
from app.db.models.agent import Agent
from app.db.models.agent_trigger import AgentTrigger
from app.repositories import routine_fleet as fleet_repo
from app.repositories.routine_fleet import RunStats
from app.schemas.agent_trigger import TriggerUpdate
from app.schemas.routine_fleet import (
    FleetHealth,
    FleetSort,
    RoutineFleetBulkItem,
    RoutineFleetBulkRequest,
    RoutineFleetBulkResult,
    RoutineFleetItem,
    RoutineFleetList,
    RoutineFleetSummary,
)
from app.services.access import AGENT, resolve_access, visible_resource_ids
from app.services.agent_trigger import AgentTriggerService
from app.services.authz import PrincipalService
from app.services.routine_sources import RoutineSourcesRequired
from app.services.spend import month_start

_ATTENTION_ORDER: dict[FleetHealth, int] = {
    "setup_required": 0,
    "auto_stopped": 1,
    "overdue": 2,
    "failing": 3,
    "budget_paused": 4,
    "never_run": 5,
    "stale": 6,
    "paused": 7,
    "active": 8,
}


def _health(
    trigger: AgentTrigger,
    *,
    stats: RunStats | None,
    blocked: int,
    now: datetime,
    stale_after: timedelta,
) -> tuple[FleetHealth, dict[str, bool]]:
    """The headline state and flags for one routine, most-blocking first.

    `stale` is an active routine whose last fire (or creation, if it never
    fired) is older than the caller's threshold; `overdue` is an active
    schedule whose next fire is already past, which the heartbeat should
    have claimed. A paused routine is neither: somebody stopped it on
    purpose, and flagging it stale would bury the ones nobody stopped.
    """
    last_activity = trigger.last_fired_at or trigger.created_at
    never_run = trigger.last_fired_at is None and stats is None
    flags = {
        "never_run": never_run,
        "stale": trigger.is_active and now - last_activity > stale_after,
        "overdue": bool(
            trigger.is_active
            and trigger.next_fire_at is not None
            and trigger.next_fire_at < now
            and trigger.fire_in_flight_since is None
        ),
        "failing": trigger.consecutive_failures > 0
        or (stats is not None and stats.failed_runs_window > 0)
        or blocked > 0,
        "setup_required": trigger.setup_required,
        "paused_for_budget": bool(
            trigger.is_active
            and trigger.monthly_budget_usd is not None
            and (stats.spent_this_month if stats else Decimal(0)) >= trigger.monthly_budget_usd
        ),
    }
    if flags["setup_required"]:
        health: FleetHealth = "setup_required"
    elif not trigger.is_active and trigger.auto_stopped_at is not None:
        health = "auto_stopped"
    elif not trigger.is_active:
        health = "paused"
    elif flags["paused_for_budget"]:
        health = "budget_paused"
    elif flags["overdue"]:
        health = "overdue"
    elif flags["failing"]:
        health = "failing"
    elif never_run:
        health = "never_run"
    elif flags["stale"]:
        health = "stale"
    else:
        health = "active"
    return health, flags


class RoutineFleetService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.triggers = AgentTriggerService(db)

    async def _visible(self, ctx: AuthContext) -> list[tuple[AgentTrigger, Agent]]:
        visible = await visible_resource_ids(
            self.db, ctx, resource_type=AGENT, perm=Perm.AGENTS_VIEW
        )
        return await fleet_repo.list_visible(
            self.db,
            organization_id=ctx.organization_id,
            user_id=ctx.user_id,
            view_scope=PrincipalService.scope_for(ctx, Perm.AGENTS_VIEW),
            shared_ids=visible or [],
        )

    async def list_fleet(
        self,
        ctx: AuthContext,
        *,
        health: FleetHealth | None = None,
        agent_id: UUID | None = None,
        trigger_type: str | None = None,
        search: str | None = None,
        sort: FleetSort = "attention",
        window_days: int = 30,
        stale_after_days: int = 14,
        skip: int = 0,
        limit: int = 50,
        now: datetime | None = None,
    ) -> RoutineFleetList:
        """Every routine the caller may see, triaged; summary over the whole
        visible fleet, `total` and the page over the filtered set."""
        now = now or datetime.now(UTC)
        rows = await self._visible(ctx)
        ids = [trigger.id for trigger, _ in rows]
        stats = await fleet_repo.run_stats(
            self.db,
            organization_id=ctx.organization_id,
            trigger_ids=ids,
            window_start=now - timedelta(days=window_days),
            month_start=month_start(now),
        )
        blocked = await fleet_repo.blocked_attempts(
            self.db,
            organization_id=ctx.organization_id,
            trigger_ids=ids,
            window_start=now - timedelta(days=window_days),
        )
        can_run: dict[UUID, bool] = {}
        can_edit: dict[UUID, bool] = {}
        items: list[RoutineFleetItem] = []
        for trigger, agent in rows:
            if agent.id not in can_run:
                can_run[agent.id] = await resolve_access(
                    self.db, ctx, agent, Perm.AGENTS_RUN, resource_type=AGENT
                )
                can_edit[agent.id] = await resolve_access(
                    self.db, ctx, agent, Perm.AGENTS_EDIT, resource_type=AGENT
                )
            row_stats = stats.get(trigger.id)
            row_blocked = blocked.get(trigger.id, 0)
            headline, flags = _health(
                trigger,
                stats=row_stats,
                blocked=row_blocked,
                now=now,
                stale_after=timedelta(days=stale_after_days),
            )
            items.append(
                RoutineFleetItem(
                    trigger_id=trigger.id,
                    agent_id=agent.id,
                    agent_name=agent.name,
                    agent_slug=agent.slug,
                    name=trigger.name,
                    trigger_type=cast(Literal["schedule", "event"], trigger.trigger_type),
                    schedule_kind=cast(Literal["interval", "cron"], trigger.schedule_kind),
                    interval_seconds=trigger.interval_seconds,
                    cron_expression=trigger.cron_expression,
                    time_zone=trigger.time_zone,
                    event_source=trigger.event_source,
                    is_active=trigger.is_active,
                    can_manage=can_run[agent.id]
                    and (can_edit[agent.id] or trigger.created_by_user_id == ctx.subject_id),
                    health=headline,
                    created_by_user_id=trigger.created_by_user_id,
                    last_fired_at=trigger.last_fired_at,
                    next_fire_at=trigger.next_fire_at,
                    ends_at=trigger.ends_at,
                    last_run_status=row_stats.last_run_status if row_stats else None,
                    last_run_at=row_stats.last_run_at if row_stats else None,
                    consecutive_failures=trigger.consecutive_failures,
                    max_failures=trigger.max_failures,
                    auto_stopped_at=trigger.auto_stopped_at,
                    monthly_budget_usd=trigger.monthly_budget_usd,
                    spent_this_month=row_stats.spent_this_month if row_stats else Decimal(0),
                    cost_window_usd=row_stats.cost_window_usd if row_stats else Decimal(0),
                    runs_window=row_stats.runs_window if row_stats else 0,
                    failed_runs_window=row_stats.failed_runs_window if row_stats else 0,
                    blocked_attempts_window=row_blocked,
                    created_at=trigger.created_at,
                    updated_at=trigger.updated_at,
                    never_run=flags["never_run"],
                    stale=flags["stale"],
                    overdue=flags["overdue"],
                    failing=flags["failing"],
                    setup_required=flags["setup_required"],
                    paused_for_budget=flags["paused_for_budget"],
                )
            )
        summary = RoutineFleetSummary(
            total=len(items),
            active=sum(item.is_active for item in items),
            paused=sum(item.health == "paused" for item in items),
            auto_stopped=sum(item.health == "auto_stopped" for item in items),
            setup_required=sum(item.setup_required for item in items),
            budget_paused=sum(item.paused_for_budget for item in items),
            overdue=sum(item.overdue for item in items),
            failing=sum(item.failing for item in items),
            never_run=sum(item.never_run for item in items),
            stale=sum(item.stale for item in items),
            cost_window_usd=sum((item.cost_window_usd for item in items), Decimal(0)),
            runs_window=sum(item.runs_window for item in items),
            failed_runs_window=sum(item.failed_runs_window for item in items),
            blocked_attempts_window=sum(item.blocked_attempts_window for item in items),
        )
        needle = search.lower() if search else None
        filtered = [
            item
            for item in items
            if (health is None or item.health == health)
            and (agent_id is None or item.agent_id == agent_id)
            and (trigger_type is None or item.trigger_type == trigger_type)
            and (
                needle is None
                or needle in (item.name or "").lower()
                or needle in item.agent_name.lower()
            )
        ]
        filtered.sort(key=_sort_key(sort))
        return RoutineFleetList(
            items=filtered[skip : skip + limit],
            total=len(filtered),
            summary=summary,
            window_days=window_days,
            stale_after_days=stale_after_days,
            generated_at=now,
        )

    async def bulk(self, ctx: AuthContext, data: RoutineFleetBulkRequest) -> RoutineFleetBulkResult:
        """Pause or resume each named routine the caller may manage.

        A routine the caller cannot see, or may not manage, is refused as
        `not_manageable` without saying which — ids stay unprobeable, as on
        the per-agent write path. Already in the target state is `unchanged`
        and writes nothing (no audit entry, no health reset). Each change
        runs in its own savepoint through the ordinary update path, which
        audits it; one refusal does not roll back the rest.
        """
        target = data.action == "resume"
        # Plain values, snapshotted before any savepoint rollback can expire
        # the ORM rows they came from (an expired attribute read in an async
        # session is a lazy load, which raises rather than answering).
        visible = {
            trigger.id: (trigger.agent_id, trigger.is_active)
            for trigger, _ in await self._visible(ctx)
        }
        items: list[RoutineFleetBulkItem] = []
        for trigger_id in data.trigger_ids:
            row = visible.get(trigger_id)
            if row is None:
                items.append(
                    RoutineFleetBulkItem(
                        trigger_id=trigger_id, outcome="refused", reason="not_manageable"
                    )
                )
                continue
            agent_id, was_active = row
            if was_active is target:
                items.append(
                    RoutineFleetBulkItem(
                        trigger_id=trigger_id, outcome="unchanged", is_active=target
                    )
                )
                continue
            try:
                async with self.db.begin_nested():
                    updated = await self.triggers.update(
                        ctx, agent_id, trigger_id, TriggerUpdate(is_active=target)
                    )
            except RoutineSourcesRequired:
                items.append(
                    RoutineFleetBulkItem(
                        trigger_id=trigger_id,
                        outcome="refused",
                        reason="setup_required",
                        is_active=was_active,
                    )
                )
            except AppException:
                items.append(
                    RoutineFleetBulkItem(
                        trigger_id=trigger_id,
                        outcome="refused",
                        reason="not_manageable",
                        is_active=was_active,
                    )
                )
            except SpecValidationError:
                # The agent's stored spec no longer parses; one broken agent
                # must not fail a fleet-wide hygiene batch. The routine is
                # left exactly as it was and named in the answer.
                items.append(
                    RoutineFleetBulkItem(
                        trigger_id=trigger_id,
                        outcome="refused",
                        reason="invalid_agent",
                        is_active=was_active,
                    )
                )
            else:
                items.append(
                    RoutineFleetBulkItem(
                        trigger_id=trigger_id, outcome="changed", is_active=updated.is_active
                    )
                )
        return RoutineFleetBulkResult(
            action=data.action,
            items=items,
            changed=sum(item.outcome == "changed" for item in items),
            unchanged=sum(item.outcome == "unchanged" for item in items),
            refused=sum(item.outcome == "refused" for item in items),
        )


def _sort_key(sort: FleetSort) -> Callable[[RoutineFleetItem], tuple[object, ...]]:
    if sort == "cost":
        return lambda item: (-item.cost_window_usd, item.agent_name)
    if sort == "next_fire":
        return lambda item: (item.next_fire_at is None, item.next_fire_at, item.agent_name)
    if sort == "last_fired":
        return lambda item: (item.last_fired_at is not None, item.last_fired_at, item.agent_name)
    if sort == "name":
        return lambda item: ((item.name or item.agent_name).lower(), item.agent_name)
    return lambda item: (_ATTENTION_ORDER[item.health], -item.cost_window_usd, item.agent_name)
