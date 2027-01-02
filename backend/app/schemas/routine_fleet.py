"""Schemas for the routine fleet admin view: every routine in an organization,
with the health, failure and cost facts an operator triages a fleet by.

Clean-room pattern (bot-team slice 2): the shape is ours, modelled on the
routine rows T3OS already stores; no third-party code or text.
"""

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator

from app.schemas.base import BaseSchema

FleetHealth = Literal[
    "active",
    "paused",
    "auto_stopped",
    "setup_required",
    "budget_paused",
    "overdue",
    "failing",
    "never_run",
    "stale",
]
"""One headline state per routine, most-blocking first. The boolean flags on
the item carry the rest, so a filter can ask for every stale routine whether
or not stale is its headline."""

FleetSort = Literal["attention", "next_fire", "last_fired", "cost", "name"]


class RoutineFleetItem(BaseSchema):
    trigger_id: UUID
    agent_id: UUID
    agent_name: str
    agent_slug: str
    name: str | None = None
    trigger_type: Literal["schedule", "event"]
    schedule_kind: Literal["interval", "cron"]
    interval_seconds: int | None = None
    cron_expression: str | None = None
    time_zone: str | None = None
    event_source: str | None = None
    is_active: bool
    can_manage: bool = False
    health: FleetHealth
    never_run: bool = False
    stale: bool = False
    overdue: bool = False
    failing: bool = False
    setup_required: bool = False
    paused_for_budget: bool = False
    created_by_user_id: UUID | None = None
    last_fired_at: datetime | None = None
    next_fire_at: datetime | None = None
    ends_at: datetime | None = None
    last_run_status: str | None = None
    last_run_at: datetime | None = None
    consecutive_failures: int = 0
    max_failures: int | None = None
    auto_stopped_at: datetime | None = None
    monthly_budget_usd: Decimal | None = None
    spent_this_month: Decimal = Decimal(0)
    cost_window_usd: Decimal = Decimal(0)
    runs_window: int = 0
    failed_runs_window: int = 0
    blocked_attempts_window: int = 0
    created_at: datetime
    updated_at: datetime | None = None


class RoutineFleetSummary(BaseSchema):
    total: int = 0
    active: int = 0
    paused: int = 0
    auto_stopped: int = 0
    setup_required: int = 0
    budget_paused: int = 0
    overdue: int = 0
    failing: int = 0
    never_run: int = 0
    stale: int = 0
    cost_window_usd: Decimal = Decimal(0)
    runs_window: int = 0
    failed_runs_window: int = 0
    blocked_attempts_window: int = 0


class RoutineFleetList(BaseSchema):
    items: list[RoutineFleetItem]
    total: int
    summary: RoutineFleetSummary
    window_days: int
    stale_after_days: int
    generated_at: datetime


class RoutineFleetBulkRequest(BaseSchema):
    action: Literal["pause", "resume"]
    trigger_ids: list[UUID] = Field(min_length=1, max_length=100)

    @field_validator("trigger_ids")
    @classmethod
    def _unique(cls, value: list[UUID]) -> list[UUID]:
        """A routine named twice is acted on once, in the order first named."""
        return list(dict.fromkeys(value))


class RoutineFleetBulkItem(BaseSchema):
    trigger_id: UUID
    outcome: Literal["changed", "unchanged", "refused"]
    reason: str | None = None
    """Bounded refusal code (`not_manageable`, `setup_required`, `invalid_agent`);
    never a provider error, prompt or credential."""
    is_active: bool | None = None


class RoutineFleetBulkResult(BaseSchema):
    action: Literal["pause", "resume"]
    items: list[RoutineFleetBulkItem]
    changed: int
    unchanged: int
    refused: int
