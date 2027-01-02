"""Routine fleet admin against Postgres: aggregates, isolation, bulk audit."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.agent import Agent, AgentVersion
from app.db.models.agent_run import AgentRun
from app.db.models.agent_trigger import AgentTrigger, TriggerAttempt
from app.db.models.audit_log import AppAdminAuditLog
from app.db.models.organization import Organization
from app.db.models.user import User
from app.repositories import agent_trigger_repo
from app.repositories import routine_fleet as fleet_repo
from app.schemas.agent_trigger import TriggerCreate, TriggerUpdate
from app.schemas.routine_fleet import RoutineFleetBulkRequest
from app.services.agent_trigger import AgentTriggerService
from app.services.routine_fleet import RoutineFleetService
from tests.integration.virtual_table_support import ctx_for, make_org, make_user

pytestmark = [pytest.mark.anyio, pytest.mark.security]

_NOW = datetime.now(UTC)


async def _agent(db: AsyncSession, org: Organization, owner: User, name: str = "Clerk") -> Agent:
    agent = Agent(
        organization_id=org.id,
        owner_user_id=owner.id,
        name=name,
        slug=f"{name.lower()}-{uuid.uuid4().hex[:8]}",
        draft_spec={"name": name},
    )
    db.add(agent)
    await db.flush()
    # Published, as a routine's agent is in practice: the update path the bulk
    # action delegates to parses the runnable version's spec.
    version = AgentVersion(
        id=uuid.uuid4(),
        organization_id=org.id,
        agent_id=agent.id,
        version=1,
        spec={"name": name},
    )
    db.add(version)
    await db.flush()
    agent.current_version_id = version.id
    await db.flush()
    return agent


async def _routine(
    db: AsyncSession, agent: Agent, creator: User, *, name: str, **overrides: object
) -> AgentTrigger:
    trigger = await agent_trigger_repo.create(
        db,
        organization_id=agent.organization_id,
        agent_id=agent.id,
        created_by_user_id=creator.id,
        prompt="Summarise the orders",
        name=name,
        trigger_type="schedule",
        schedule_kind="interval",
        interval_seconds=3600,
        cron_expression=None,
        event_source=None,
        event_config={},
        event_secret_encrypted=None,
        secret_key_version=None,
        environment_id=None,
        next_fire_at=_NOW + timedelta(hours=1),
    )
    for field, value in overrides.items():
        setattr(trigger, field, value)
    await db.flush()
    return trigger


async def _run(
    db: AsyncSession,
    trigger: AgentTrigger,
    *,
    status: str,
    started_at: datetime,
    cost: str,
) -> None:
    db.add(
        AgentRun(
            organization_id=trigger.organization_id,
            agent_id=trigger.agent_id,
            trigger_id=trigger.id,
            status=status,
            started_at=started_at,
            cost_usd=Decimal(cost),
        )
    )
    await db.flush()


async def test_the_fleet_aggregates_runs_attempts_and_cost(db: AsyncSession) -> None:
    owner = await make_user(db)
    org = await make_org(db, owner=owner)
    agent = await _agent(db, org, owner)
    busy = await _routine(db, agent, owner, name="Busy", last_fired_at=_NOW - timedelta(hours=1))
    await _routine(db, agent, owner, name="Idle")
    await _run(db, busy, status="completed", started_at=_NOW - timedelta(hours=1), cost="2.00")
    await _run(db, busy, status="failed", started_at=_NOW - timedelta(hours=2), cost="1.00")
    await _run(db, busy, status="completed", started_at=_NOW - timedelta(days=90), cost="7.00")
    db.add(
        TriggerAttempt(
            organization_id=org.id,
            trigger_id=busy.id,
            activation_id=uuid.uuid4(),
            status="blocked",
            stage="preparation",
            reason="preparation_failed",
            occurred_at=_NOW - timedelta(hours=3),
        )
    )
    db.add(
        TriggerAttempt(
            organization_id=org.id,
            trigger_id=busy.id,
            activation_id=uuid.uuid4(),
            status="skipped",
            stage="check",
            reason="skipped_by_check",
            occurred_at=_NOW - timedelta(hours=3),
        )
    )
    await db.flush()

    result = await RoutineFleetService(db).list_fleet(ctx_for(owner, org), now=_NOW)
    by_name = {item.name: item for item in result.items}
    assert by_name["Busy"].cost_window_usd == Decimal("3.000000")
    assert by_name["Busy"].runs_window == 2
    assert by_name["Busy"].failed_runs_window == 1
    assert by_name["Busy"].blocked_attempts_window == 1
    assert by_name["Busy"].last_run_status == "completed"
    assert by_name["Busy"].health == "failing"
    assert by_name["Idle"].health == "never_run"
    assert by_name["Idle"].cost_window_usd == Decimal(0)
    assert result.summary.total == 2
    assert result.summary.cost_window_usd == Decimal("3.000000")
    assert result.summary.never_run == 1


async def test_the_fleet_never_crosses_organizations(db: AsyncSession) -> None:
    owner = await make_user(db)
    org = await make_org(db, owner=owner)
    agent = await _agent(db, org, owner)
    mine = await _routine(db, agent, owner, name="Mine")
    other_owner = await make_user(db)
    other_org = await make_org(db, owner=other_owner)
    other_agent = await _agent(db, other_org, other_owner, name="Foreign")
    foreign = await _routine(db, other_agent, other_owner, name="Foreign routine")

    service = RoutineFleetService(db)
    result = await service.list_fleet(ctx_for(owner, org), now=_NOW)
    assert [item.trigger_id for item in result.items] == [mine.id]

    bulk = await service.bulk(
        ctx_for(owner, org),
        RoutineFleetBulkRequest(action="pause", trigger_ids=[foreign.id]),
    )
    assert bulk.refused == 1
    assert bulk.items[0].reason == "not_manageable"
    await db.refresh(foreign)
    assert foreign.is_active is True


async def test_bulk_pause_and_resume_are_audited_per_routine(db: AsyncSession) -> None:
    owner = await make_user(db)
    org = await make_org(db, owner=owner)
    agent = await _agent(db, org, owner)
    ctx = ctx_for(owner, org)
    # Created through the service, as real routines are: creation admits the
    # source review a later resume re-checks, which a bare row has not got.
    triggers = AgentTriggerService(db)
    first = await triggers.create(
        ctx, agent.id, TriggerCreate(prompt="First", name="First", interval_seconds=3600)
    )
    second = await triggers.create(
        ctx, agent.id, TriggerCreate(prompt="Second", name="Second", interval_seconds=3600)
    )
    await triggers.update(ctx, agent.id, second.id, TriggerUpdate(is_active=False))
    service = RoutineFleetService(db)

    paused = await service.bulk(
        ctx, RoutineFleetBulkRequest(action="pause", trigger_ids=[first.id, second.id])
    )
    assert (paused.changed, paused.unchanged, paused.refused) == (1, 1, 0)
    await db.refresh(first)
    assert first.is_active is False

    resumed = await service.bulk(
        ctx, RoutineFleetBulkRequest(action="resume", trigger_ids=[first.id, second.id])
    )
    assert (resumed.changed, resumed.unchanged, resumed.refused) == (2, 0, 0)
    await db.refresh(first)
    await db.refresh(second)
    assert first.is_active is True and second.is_active is True
    assert first.next_fire_at is not None and first.next_fire_at > _NOW

    actions = (
        (
            await db.execute(
                select(AppAdminAuditLog.action)
                .where(AppAdminAuditLog.organization_id == org.id)
                .order_by(AppAdminAuditLog.seq)
            )
        )
        .scalars()
        .all()
    )
    assert actions.count("agent.trigger_paused") == 2  # setup pause + bulk pause
    assert actions.count("agent.trigger_resumed") == 2


async def test_bulk_resume_refuses_a_routine_still_needing_setup(db: AsyncSession) -> None:
    owner = await make_user(db)
    org = await make_org(db, owner=owner)
    agent = await _agent(db, org, owner)
    pending = await _routine(
        db,
        agent,
        owner,
        name="Pending",
        is_active=False,
        approved_sources={"pending_review": True},
    )
    result = await RoutineFleetService(db).bulk(
        ctx_for(owner, org),
        RoutineFleetBulkRequest(action="resume", trigger_ids=[pending.id]),
    )
    assert result.refused == 1
    assert result.items[0].reason == "setup_required"
    await db.refresh(pending)
    assert pending.is_active is False


async def test_empty_aggregates_answer_empty(db: AsyncSession) -> None:
    owner = await make_user(db)
    org = await make_org(db, owner=owner)
    assert (
        await fleet_repo.run_stats(
            db, organization_id=org.id, trigger_ids=[], window_start=_NOW, month_start=_NOW
        )
        == {}
    )
    assert (
        await fleet_repo.blocked_attempts(
            db, organization_id=org.id, trigger_ids=[], window_start=_NOW
        )
        == {}
    )


async def test_bulk_no_op_still_needs_manage_rights_and_reads_current_state(
    db: AsyncSession,
) -> None:
    """A no-op is not a shortcut around authorization or the locked state.

    A member who can see and run the owner's org-visible agent, but did not
    create its routines and holds no edit grant, is refused even when the
    routine is already in the target state — in both directions — and a
    state change landing after the fleet listing is what the answer reports.
    """
    owner = await make_user(db)
    org = await make_org(db, owner=owner)
    agent = await _agent(db, org, owner)
    agent.visibility = "org"
    paused = await _routine(db, agent, owner, name="Paused", is_active=False)
    active = await _routine(db, agent, owner, name="Active", is_active=True)
    member = await make_user(db)
    service = RoutineFleetService(db)
    member_ctx = ctx_for(member, org, role="member")

    refused_pause = await service.bulk(
        member_ctx, RoutineFleetBulkRequest(action="pause", trigger_ids=[paused.id])
    )
    assert refused_pause.items[0].outcome == "refused"
    assert refused_pause.items[0].reason == "not_manageable"
    assert refused_pause.items[0].is_active is None
    refused_resume = await service.bulk(
        member_ctx, RoutineFleetBulkRequest(action="resume", trigger_ids=[active.id])
    )
    assert refused_resume.items[0].outcome == "refused"
    assert refused_resume.items[0].reason == "not_manageable"

    # The owner pausing an already-paused routine is an authorized no-op:
    # unchanged, and no audit entry is written for it.
    owner_ctx = ctx_for(owner, org)
    before = (
        (
            await db.execute(
                select(AppAdminAuditLog).where(AppAdminAuditLog.organization_id == org.id)
            )
        )
        .scalars()
        .all()
    )
    noop = await service.bulk(
        owner_ctx, RoutineFleetBulkRequest(action="pause", trigger_ids=[paused.id])
    )
    assert noop.items[0].outcome == "unchanged"
    after = (
        (
            await db.execute(
                select(AppAdminAuditLog).where(AppAdminAuditLog.organization_id == org.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(after) == len(before)

    # Someone else pauses `active` after the listing snapshot: the bulk
    # answer must report the current locked state, not claim a change.
    original_visible = service._visible

    async def visible_then_flip(ctx):  # type: ignore[no-untyped-def]
        rows = await original_visible(ctx)
        active.is_active = False
        await db.flush()
        return rows

    service._visible = visible_then_flip  # type: ignore[method-assign]
    flipped = await service.bulk(
        owner_ctx, RoutineFleetBulkRequest(action="pause", trigger_ids=[active.id])
    )
    assert flipped.items[0].outcome == "unchanged"
    assert flipped.items[0].is_active is False
