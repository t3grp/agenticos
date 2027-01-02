"""Routine fleet admin: health derivation, triage ordering, bulk outcomes.

The database halves (visibility predicate, run/attempt aggregates, audit on
bulk change) are proven against Postgres in
`tests/integration/test_routine_fleet.py`; here the service logic runs over
rows built in memory.
"""

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import BaseModel, ValidationError

from app.api.routes.v1.agent_triggers import routine_fleet, routine_fleet_bulk
from app.core.exceptions import NotFoundError
from app.core.permissions import AuthContext, OrgRoleName
from app.db.models.agent import Agent
from app.db.models.agent_trigger import AgentTrigger
from app.repositories.routine_fleet import RunStats
from app.schemas.routine_fleet import RoutineFleetBulkRequest
from app.services import routine_fleet as fleet_service
from app.services.routine_fleet import RoutineFleetService, _health
from app.services.routine_sources import RoutineSourcesRequired

pytestmark = pytest.mark.anyio

_NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
_CTX = AuthContext(user_id=uuid.uuid4(), organization_id=uuid.uuid4(), role=OrgRoleName.OWNER.value)


def _trigger(**overrides: object) -> AgentTrigger:
    values: dict[str, object] = {
        "id": uuid.uuid4(),
        "organization_id": _CTX.organization_id,
        "agent_id": uuid.uuid4(),
        "created_by_user_id": _CTX.user_id,
        "is_active": True,
        "name": "Orders digest",
        "trigger_type": "schedule",
        "schedule_kind": "interval",
        "interval_seconds": 3600,
        "next_fire_at": _NOW + timedelta(hours=1),
        "last_fired_at": _NOW - timedelta(hours=1),
        "consecutive_failures": 0,
        "max_failures": 3,
        "created_at": _NOW - timedelta(days=60),
        "updated_at": _NOW,
    }
    values.update(overrides)
    return AgentTrigger(**values)  # type: ignore[arg-type]


def _stats(**overrides: object) -> RunStats:
    values: dict[str, object] = {
        "cost_window_usd": Decimal("1.50"),
        "spent_this_month": Decimal("0.50"),
        "runs_window": 4,
        "failed_runs_window": 0,
        "last_run_status": "completed",
        "last_run_at": _NOW - timedelta(hours=1),
    }
    values.update(overrides)
    return RunStats(**values)  # type: ignore[arg-type]


def _headline(trigger: AgentTrigger, stats: RunStats | None = None, blocked: int = 0) -> str:
    health, _ = _health(
        trigger, stats=stats, blocked=blocked, now=_NOW, stale_after=timedelta(days=14)
    )
    return health


def test_health_names_the_most_blocking_state_first() -> None:
    assert _headline(_trigger(), _stats()) == "active"
    assert _headline(_trigger(is_active=False), _stats()) == "paused"
    assert _headline(_trigger(is_active=False, auto_stopped_at=_NOW), _stats()) == "auto_stopped"
    setup = _trigger(approved_sources={"pending_review": True})
    assert _headline(setup, _stats()) == "setup_required"
    budget = _trigger(monthly_budget_usd=Decimal("0.50"))
    assert _headline(budget, _stats()) == "budget_paused"
    assert _headline(_trigger(next_fire_at=_NOW - timedelta(minutes=5)), _stats()) == "overdue"
    in_flight = _trigger(
        next_fire_at=_NOW - timedelta(minutes=5), fire_in_flight_since=_NOW - timedelta(minutes=4)
    )
    assert _headline(in_flight, _stats()) == "active"
    assert _headline(_trigger(consecutive_failures=2), _stats()) == "failing"
    assert _headline(_trigger(), _stats(failed_runs_window=1)) == "failing"
    assert _headline(_trigger(), _stats(), blocked=2) == "failing"
    assert _headline(_trigger(last_fired_at=None)) == "never_run"
    stale = _trigger(last_fired_at=_NOW - timedelta(days=30))
    assert _headline(stale, _stats(last_run_at=_NOW - timedelta(days=30))) == "stale"
    # A paused routine is not stale or overdue: somebody stopped it on purpose.
    paused_old = _trigger(
        is_active=False,
        last_fired_at=_NOW - timedelta(days=30),
        next_fire_at=_NOW - timedelta(days=1),
    )
    health, flags = _health(
        paused_old, stats=_stats(), blocked=0, now=_NOW, stale_after=timedelta(days=14)
    )
    assert health == "paused"
    assert flags["stale"] is False and flags["overdue"] is False


def _agent(trigger: AgentTrigger, name: str = "Clerk") -> Agent:
    return Agent(
        id=trigger.agent_id,
        organization_id=_CTX.organization_id,
        owner_user_id=_CTX.user_id,
        name=name,
        slug=f"clerk-{trigger.agent_id.hex[:6]}",
    )


async def _fleet(monkeypatch: pytest.MonkeyPatch, rows, stats, blocked, **kwargs):  # type: ignore[no-untyped-def]
    service = RoutineFleetService(MagicMock())
    monkeypatch.setattr(service, "_visible", AsyncMock(return_value=rows))
    monkeypatch.setattr(fleet_service.fleet_repo, "run_stats", AsyncMock(return_value=stats))
    monkeypatch.setattr(
        fleet_service.fleet_repo, "blocked_attempts", AsyncMock(return_value=blocked)
    )
    monkeypatch.setattr(fleet_service, "resolve_access", AsyncMock(return_value=True))
    return await service.list_fleet(_CTX, now=_NOW, **kwargs)


async def test_the_fleet_summarises_the_whole_visible_set_and_pages_the_filtered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    healthy = _trigger(name="Healthy")
    failing = _trigger(name="Failing", consecutive_failures=1)
    paused = _trigger(name="Paused", is_active=False)
    rows = [(row, _agent(row)) for row in (healthy, failing, paused)]
    stats = {row.id: _stats() for row, _ in rows}
    result = await _fleet(monkeypatch, rows, stats, {failing.id: 3}, limit=2)
    assert result.summary.total == 3
    assert result.summary.active == 2
    assert result.summary.paused == 1
    assert result.summary.failing == 1
    assert result.summary.cost_window_usd == Decimal("4.50")
    assert result.summary.blocked_attempts_window == 3
    assert result.total == 3
    # Attention order: failing before paused before active.
    assert [item.name for item in result.items] == ["Failing", "Paused"]
    assert all(item.can_manage for item in result.items)

    only_failing = await _fleet(monkeypatch, rows, stats, {}, health="failing")
    assert [item.name for item in only_failing.items] == ["Failing"]
    assert only_failing.summary.total == 3

    searched = await _fleet(monkeypatch, rows, stats, {}, search="health")
    assert [item.name for item in searched.items] == ["Healthy"]
    by_agent = await _fleet(monkeypatch, rows, stats, {}, agent_id=paused.agent_id)
    assert [item.name for item in by_agent.items] == ["Paused"]
    by_type = await _fleet(monkeypatch, rows, stats, {}, trigger_type="event")
    assert by_type.items == [] and by_type.total == 0


async def test_every_sort_orders_the_fleet(monkeypatch: pytest.MonkeyPatch) -> None:
    cheap = _trigger(
        name="Bravo",
        next_fire_at=_NOW + timedelta(hours=2),
        last_fired_at=_NOW - timedelta(hours=3),
    )
    pricey = _trigger(
        name="Alpha",
        last_fired_at=None,
        trigger_type="event",
        event_source="webhook",
        next_fire_at=None,
    )
    rows = [(cheap, _agent(cheap)), (pricey, _agent(pricey))]
    stats = {
        cheap.id: _stats(cost_window_usd=Decimal("1")),
        pricey.id: _stats(cost_window_usd=Decimal("9")),
    }
    for sort, first in (
        ("cost", "Alpha"),
        ("next_fire", "Bravo"),
        ("last_fired", "Alpha"),
        ("name", "Alpha"),
    ):
        result = await _fleet(monkeypatch, rows, stats, {}, sort=sort)  # type: ignore[arg-type]
        assert result.items[0].name == first, sort


async def test_an_empty_fleet_is_an_empty_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    result = await _fleet(monkeypatch, [], {}, {})
    assert result.items == [] and result.total == 0 and result.summary.total == 0


def _bulk_service(monkeypatch: pytest.MonkeyPatch, rows, set_active):  # type: ignore[no-untyped-def]
    db = MagicMock()

    @asynccontextmanager
    async def nested():  # type: ignore[no-untyped-def]
        yield

    db.begin_nested = nested
    service = RoutineFleetService(db)
    monkeypatch.setattr(service, "_visible", AsyncMock(return_value=rows))
    service.triggers.set_active = set_active  # type: ignore[method-assign]
    return service


async def test_bulk_reports_each_routine_on_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    changed, already, setup, refused = (_trigger() for _ in range(4))
    already.is_active = False
    rows = [(row, _agent(row)) for row in (changed, already, setup, refused)]
    outcomes = {
        changed.id: (SimpleNamespace(is_active=False), True),
        already.id: (SimpleNamespace(is_active=False), False),
        setup.id: RoutineSourcesRequired(),
        refused.id: NotFoundError(),
    }

    async def set_active(ctx, agent_id, trigger_id, *, is_active):  # type: ignore[no-untyped-def]
        outcome = outcomes[trigger_id]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    service = _bulk_service(monkeypatch, rows, set_active)
    missing = uuid.uuid4()
    result = await service.bulk(
        _CTX,
        RoutineFleetBulkRequest(
            action="pause",
            trigger_ids=[changed.id, already.id, setup.id, refused.id, missing, changed.id],
        ),
    )
    assert (result.changed, result.unchanged, result.refused) == (1, 1, 3)
    by_id = {item.trigger_id: item for item in result.items}
    assert by_id[changed.id].outcome == "changed" and by_id[changed.id].is_active is False
    assert by_id[already.id].outcome == "unchanged"
    assert by_id[setup.id].reason == "setup_required"
    assert by_id[refused.id].reason == "not_manageable"
    assert by_id[missing].reason == "not_manageable" and by_id[missing].is_active is None
    # The duplicate id was acted on once.
    assert len(result.items) == 5


async def test_bulk_refuses_a_routine_whose_agent_spec_no_longer_parses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = _trigger()

    class _Spec(BaseModel):
        name: str

    async def set_active(ctx, agent_id, trigger_id, *, is_active):  # type: ignore[no-untyped-def]
        return _Spec.model_validate({})

    service = _bulk_service(monkeypatch, [(broken, _agent(broken))], set_active)
    result = await service.bulk(
        _CTX, RoutineFleetBulkRequest(action="pause", trigger_ids=[broken.id])
    )
    assert result.refused == 1
    assert result.items[0].reason == "invalid_agent"
    assert result.items[0].is_active is None
    assert issubclass(ValidationError, Exception)


async def test_bulk_resume_targets_active(monkeypatch: pytest.MonkeyPatch) -> None:
    paused = _trigger(is_active=False)
    seen: list[bool] = []

    async def set_active(ctx, agent_id, trigger_id, *, is_active):  # type: ignore[no-untyped-def]
        seen.append(is_active)
        return SimpleNamespace(is_active=True), True

    service = _bulk_service(monkeypatch, [(paused, _agent(paused))], set_active)
    result = await service.bulk(
        _CTX, RoutineFleetBulkRequest(action="resume", trigger_ids=[paused.id])
    )
    assert seen == [True]
    assert result.items[0].outcome == "changed" and result.items[0].is_active is True


async def test_the_routes_delegate_to_the_fleet_service() -> None:
    service = MagicMock(
        list_fleet=AsyncMock(return_value="fleet"), bulk=AsyncMock(return_value="bulk")
    )
    assert await routine_fleet(_CTX, service) == "fleet"
    body = RoutineFleetBulkRequest(action="pause", trigger_ids=[uuid.uuid4()])
    assert await routine_fleet_bulk(body, _CTX, service) == "bulk"
    service.list_fleet.assert_awaited_once()
    service.bulk.assert_awaited_once_with(_CTX, body)
