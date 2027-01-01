"""Shared Memory task leases against a real database.

The guarantees under test are the fleet-operations ones: exactly one
holder per task however claims interleave, a heartbeat that keeps a
lease alive and an expiry that makes the task reclaimable in the change
feed, explicit reassignment by an admin only, and the personal-space
rule that a proposed claim is not ownership.
"""

import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.agents.audience import RunAudience
from app.agents.capabilities.shared_memory import _toolset as toolset_module
from app.agents.capabilities.shared_memory._toolset import SharedMemoryToolset
from app.agents.deps import AgentDeps
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.db.models.agent import Agent
from app.db.models.organization import Organization, OrganizationMember
from app.db.models.user import User
from app.services.shared_memory import MemoryActor, SharedMemoryService
from tests.integration.virtual_table_support import make_org, make_user

pytestmark = pytest.mark.anyio

RUN = uuid.uuid4()
CONVERSATION = uuid.uuid4()


async def _world(db: AsyncSession) -> SimpleNamespace:
    owner = await make_user(db)
    org = await make_org(db, owner=owner)
    member = await make_user(db)
    db.add(
        OrganizationMember(
            id=uuid.uuid4(), organization_id=org.id, user_id=member.id, role="member"
        )
    )
    outsider = await make_user(db)
    agent = Agent(
        id=uuid.uuid4(), organization_id=org.id, slug=f"a-{uuid.uuid4().hex[:8]}", name="Agent"
    )
    other_agent = Agent(
        id=uuid.uuid4(), organization_id=org.id, slug=f"b-{uuid.uuid4().hex[:8]}", name="Other"
    )
    db.add_all([agent, other_agent])
    await db.flush()
    service = SharedMemoryService(db)
    owner_actor = MemoryActor(kind="user", user_id=owner.id, organization_id=org.id)
    workspace = await service.ensure_workspace_space(organization_id=org.id, actor=owner_actor)
    return SimpleNamespace(
        service=service,
        org=org,
        owner=owner,
        member=member,
        outsider=outsider,
        agent=agent,
        other_agent=other_agent,
        workspace=workspace,
        owner_actor=owner_actor,
        member_actor=MemoryActor(kind="user", user_id=member.id, organization_id=org.id),
        outsider_actor=MemoryActor(kind="user", user_id=outsider.id, organization_id=org.id),
        agent_actor=MemoryActor(
            kind="agent",
            agent_id=agent.id,
            organization_id=org.id,
            run_id=RUN,
            conversation_id=CONVERSATION,
            binding_cap="write",
            audience_user_id=member.id,
            audience_sole_listener=True,
        ),
        other_agent_actor=MemoryActor(
            kind="agent",
            agent_id=other_agent.id,
            organization_id=org.id,
            binding_cap="write",
            audience_user_id=member.id,
            audience_sole_listener=True,
        ),
    )


async def _task(world: SimpleNamespace, title: str = "Ship the thing") -> Any:
    return await world.service.write_record(
        world.owner_actor,
        world.workspace.id,
        type_name="task",
        fields={"title": title, "state": "open"},
    )


async def _force_expire(db: AsyncSession, lease: Any) -> None:
    lease.heartbeat_at = datetime.now(UTC) - timedelta(hours=2)
    lease.expires_at = datetime.now(UTC) - timedelta(hours=1)
    await db.flush()


async def test_claim_is_exclusive_and_names_the_holder(db: AsyncSession) -> None:
    world = await _world(db)
    service = world.service
    task = await _task(world)

    lease = await service.claim_task(
        world.agent_actor, world.workspace.id, task.id, ttl_seconds=600, note="on it"
    )
    assert lease.status == "active"
    assert lease.holder_kind == "agent" and lease.holder_agent_id == world.agent.id
    assert lease.run_id == RUN and lease.conversation_id == CONVERSATION
    assert lease.expires_at > lease.heartbeat_at

    with pytest.raises(ConflictError) as refused:
        await service.claim_task(world.other_agent_actor, world.workspace.id, task.id)
    details = refused.value.details or {}
    assert details["holder_agent_id"] == str(world.agent.id)
    assert details["lease_id"] == str(lease.id)
    assert details["expires_at"] == lease.expires_at.isoformat()

    # The holder re-claiming its own task conflicts too: heartbeat extends.
    with pytest.raises(ConflictError):
        await service.claim_task(world.agent_actor, world.workspace.id, task.id)

    assert "MemoryLease" in repr(lease)
    listed = await service.list_leases(world.member_actor, world.workspace.id)
    assert [entry.id for entry in listed] == [lease.id]
    with pytest.raises(AuthorizationError):
        await service.list_leases(world.outsider_actor, world.workspace.id)

    changes, _ = await service.list_changes(world.owner_actor, world.workspace.id)
    claimed = [change for change in changes if change.kind == "lease.claimed"]
    assert len(claimed) == 1
    assert claimed[0].lease_id == lease.id and claimed[0].record_id == task.id
    assert claimed[0].actor_agent_id == world.agent.id and claimed[0].actor_run_id == RUN


async def test_claim_refusals(db: AsyncSession) -> None:
    world = await _world(db)
    service = world.service
    task = await _task(world)
    decision = await service.write_record(
        world.owner_actor,
        world.workspace.id,
        type_name="decision",
        fields={"question": "q", "choice": "c"},
    )
    with pytest.raises(ValidationError):
        await service.claim_task(world.agent_actor, world.workspace.id, decision.id)
    with pytest.raises(NotFoundError):
        await service.claim_task(world.agent_actor, world.workspace.id, uuid.uuid4())
    with pytest.raises(ValidationError):
        await service.claim_task(world.agent_actor, world.workspace.id, task.id, ttl_seconds=29)
    with pytest.raises(ValidationError):
        await service.claim_task(world.agent_actor, world.workspace.id, task.id, ttl_seconds=86_401)
    with pytest.raises(ValidationError):
        await service.claim_task(
            world.agent_actor, world.workspace.id, task.id, note="key sk-" + "a" * 32
        )
    with pytest.raises(AuthorizationError):
        await service.claim_task(world.outsider_actor, world.workspace.id, task.id)

    superseded = await service.write_record(
        world.owner_actor,
        world.workspace.id,
        type_name="task",
        fields={"title": "Ship the thing", "state": "in_progress"},
        supersedes_id=task.id,
        base_version=task.version,
    )
    with pytest.raises(ConflictError):
        await service.claim_task(world.agent_actor, world.workspace.id, task.id)
    lease = await service.claim_task(world.agent_actor, world.workspace.id, superseded.id)
    assert lease.record_id == superseded.id


async def test_heartbeat_extends_and_only_for_the_holder(db: AsyncSession) -> None:
    world = await _world(db)
    service = world.service
    task = await _task(world)
    lease = await service.claim_task(world.agent_actor, world.workspace.id, task.id)
    first_expiry = lease.expires_at

    with pytest.raises(AuthorizationError):
        await service.heartbeat_lease(world.other_agent_actor, lease.id)
    with pytest.raises(AuthorizationError):
        await service.heartbeat_lease(world.member_actor, lease.id)
    with pytest.raises(NotFoundError):
        await service.heartbeat_lease(world.agent_actor, uuid.uuid4())
    with pytest.raises(ValidationError):
        await service.heartbeat_lease(world.agent_actor, lease.id, ttl_seconds=10)

    beaten = await service.heartbeat_lease(world.agent_actor, lease.id, ttl_seconds=3600)
    assert beaten.expires_at > first_expiry
    assert beaten.heartbeat_at >= lease.heartbeat_at

    # Heartbeats append no feed rows.
    changes, _ = await service.list_changes(world.owner_actor, world.workspace.id)
    assert not [change for change in changes if "heartbeat" in change.kind]


async def test_expiry_reclaims_and_surfaces_in_the_feed(db: AsyncSession) -> None:
    world = await _world(db)
    service = world.service
    task = await _task(world)
    lease = await service.claim_task(world.agent_actor, world.workspace.id, task.id)
    await _force_expire(db, lease)

    # A late heartbeat does not revive it; the expiry lands in the feed.
    with pytest.raises(ConflictError):
        await service.heartbeat_lease(world.agent_actor, lease.id)
    assert lease.status == "expired" and lease.ended_at is not None

    reclaimed = await service.claim_task(world.other_agent_actor, world.workspace.id, task.id)
    assert reclaimed.holder_agent_id == world.other_agent.id

    changes, _ = await service.list_changes(world.owner_actor, world.workspace.id)
    kinds = [change.kind for change in changes]
    assert kinds.count("lease.expired") == 1
    assert kinds.count("lease.claimed") == 2

    # The next expiry is surfaced by a writer polling the feed, not by a claim.
    await _force_expire(db, reclaimed)
    changes, _ = await service.list_changes(world.member_actor, world.workspace.id)
    assert [change.kind for change in changes].count("lease.expired") == 2
    assert reclaimed.status == "expired"

    # And an explicit sweep ends what is stale, once.
    third = await service.claim_task(world.agent_actor, world.workspace.id, task.id)
    await _force_expire(db, third)
    swept = await service.expire_leases(world.member_actor, world.workspace.id)
    assert [entry.id for entry in swept] == [third.id]
    assert await service.expire_leases(world.member_actor, world.workspace.id) == []
    with pytest.raises(AuthorizationError):
        await service.expire_leases(world.outsider_actor, world.workspace.id)

    history = await service.list_leases(world.owner_actor, world.workspace.id, include_ended=True)
    assert {entry.status for entry in history} == {"expired"}


async def test_release_and_complete(db: AsyncSession) -> None:
    world = await _world(db)
    service = world.service
    task = await _task(world)
    lease = await service.claim_task(world.agent_actor, world.workspace.id, task.id)

    with pytest.raises(AuthorizationError):
        await service.release_lease(world.other_agent_actor, lease.id)
    with pytest.raises(AuthorizationError):
        await service.release_lease(world.member_actor, lease.id)
    with pytest.raises(ValidationError):
        await service.release_lease(world.agent_actor, lease.id, outcome="dropped")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        await service.release_lease(world.agent_actor, lease.id, note="sk-" + "a" * 32)
    with pytest.raises(NotFoundError):
        await service.release_lease(world.agent_actor, uuid.uuid4())

    done = await service.release_lease(
        world.agent_actor, lease.id, outcome="completed", note="shipped"
    )
    assert done.status == "completed" and done.end_note == "shipped"
    with pytest.raises(ConflictError):
        await service.release_lease(world.agent_actor, lease.id)
    with pytest.raises(ConflictError):
        await service.heartbeat_lease(world.agent_actor, lease.id)

    # An admin may end another holder's lease; an expired one conflicts.
    second = await service.claim_task(world.agent_actor, world.workspace.id, task.id)
    released = await service.release_lease(world.owner_actor, second.id)
    assert released.status == "released"
    third = await service.claim_task(world.agent_actor, world.workspace.id, task.id)
    await _force_expire(db, third)
    with pytest.raises(ConflictError):
        await service.release_lease(world.agent_actor, third.id)
    assert third.status == "expired"

    changes, _ = await service.list_changes(world.owner_actor, world.workspace.id)
    kinds = [change.kind for change in changes]
    assert "lease.completed" in kinds and "lease.released" in kinds


async def test_reassign_is_admin_only_and_explicit(db: AsyncSession) -> None:
    world = await _world(db)
    service = world.service
    task = await _task(world)

    with pytest.raises(AuthorizationError):
        await service.reassign_task(
            world.member_actor,
            world.workspace.id,
            task.id,
            holder_kind="agent",
            holder_agent_id=world.agent.id,
        )
    with pytest.raises(AuthorizationError):
        await service.reassign_task(
            world.agent_actor,
            world.workspace.id,
            task.id,
            holder_kind="agent",
            holder_agent_id=world.other_agent.id,
        )
    with pytest.raises(ValidationError):
        await service.reassign_task(
            world.owner_actor, world.workspace.id, task.id, holder_kind="agent"
        )
    with pytest.raises(ValidationError):
        await service.reassign_task(
            world.owner_actor,
            world.workspace.id,
            task.id,
            holder_kind="agent",
            holder_agent_id=world.agent.id,
            holder_user_id=world.member.id,
        )
    with pytest.raises(NotFoundError):
        await service.reassign_task(
            world.owner_actor,
            world.workspace.id,
            task.id,
            holder_kind="user",
            holder_user_id=uuid.uuid4(),
        )
    with pytest.raises(NotFoundError):
        await service.reassign_task(
            world.owner_actor,
            world.workspace.id,
            task.id,
            holder_kind="agent",
            holder_agent_id=uuid.uuid4(),
        )

    assigned = await service.reassign_task(
        world.owner_actor,
        world.workspace.id,
        task.id,
        holder_kind="agent",
        holder_agent_id=world.agent.id,
        note="yours",
    )
    assert assigned.holder_agent_id == world.agent.id and assigned.status == "active"

    moved = await service.reassign_task(
        world.owner_actor,
        world.workspace.id,
        task.id,
        holder_kind="user",
        holder_user_id=world.member.id,
    )
    assert assigned.status == "reassigned" and assigned.end_note is None
    assert moved.holder_user_id == world.member.id

    external = await service.reassign_task(
        world.owner_actor,
        world.workspace.id,
        task.id,
        holder_kind="external",
        external_client_id="ext-1",
    )
    assert external.holder_kind == "external" and external.external_client_id == "ext-1"
    assert moved.status == "reassigned"

    changes, _ = await service.list_changes(world.owner_actor, world.workspace.id)
    kinds = [change.kind for change in changes]
    assert kinds.count("lease.assigned") == 1
    assert kinds.count("lease.reassigned") == 2


async def test_personal_space_leases_are_owner_only(db: AsyncSession) -> None:
    world = await _world(db)
    service = world.service
    personal = await service.ensure_personal_space(
        organization_id=world.org.id, user_id=world.owner.id
    )
    task = await service.write_record(
        world.owner_actor, personal.id, type_name="task", fields={"title": "Mine"}
    )
    await service.grant_access(
        world.owner_actor,
        personal.id,
        subject_kind="agent",
        subject_agent_id=world.agent.id,
        level="write",
    )
    # A write grant still only proposes in a personal space, and a
    # proposed claim is not ownership.
    granted_agent = MemoryActor(kind="agent", agent_id=world.agent.id, organization_id=world.org.id)
    with pytest.raises(AuthorizationError):
        await service.claim_task(granted_agent, personal.id, task.id)
    # Its feed poll is a writer's, but propose-only: it must not sweep.
    changes, _ = await service.list_changes(granted_agent, personal.id)
    assert changes

    lease = await service.claim_task(world.owner_actor, personal.id, task.id)
    assert lease.holder_user_id == world.owner.id
    beaten = await service.heartbeat_lease(world.owner_actor, lease.id)
    assert beaten.status == "active"
    done = await service.release_lease(world.owner_actor, lease.id, outcome="completed")
    assert done.status == "completed"


async def test_concurrent_claims_have_exactly_one_winner(engine: AsyncEngine) -> None:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as setup:
        world = await _world(setup)
        task = await _task(world)
        org_id, task_id, space_id = world.org.id, task.id, world.workspace.id
        actors = [world.agent_actor, world.other_agent_actor]
        user_ids = [world.owner.id, world.member.id, world.outsider.id]
        await setup.commit()

    async def claim(actor: MemoryActor) -> str:
        async with factory() as session:
            try:
                lease = await SharedMemoryService(session).claim_task(actor, space_id, task_id)
                await session.commit()
                return f"won:{lease.holder_agent_id}"
            except ConflictError:
                await session.rollback()
                return "conflict"

    try:
        results = await asyncio.gather(*(claim(actor) for actor in actors))
        assert sorted(result.split(":")[0] for result in results) == ["conflict", "won"]
    finally:
        async with factory() as cleanup:
            await cleanup.execute(delete(Organization).where(Organization.id == org_id))
            await cleanup.execute(delete(User).where(User.id.in_(user_ids)))
            await cleanup.commit()


@pytest.fixture
def own_session(monkeypatch: pytest.MonkeyPatch, db: AsyncSession) -> None:
    @asynccontextmanager
    async def reuse() -> Any:
        yield db

    monkeypatch.setattr(toolset_module, "get_db_context", reuse)


async def test_the_lease_tool_loop(db: AsyncSession, own_session: None) -> None:
    world = await _world(db)
    task = await _task(world)
    toolset = SharedMemoryToolset(workspace_level="write", personal_level="write")
    deps = AgentDeps(
        organization_id=world.org.id,
        agent_id=world.agent.id,
        run_id=RUN,
        conversation_id=CONVERSATION,
        audience=RunAudience(user_id=world.member.id),
    )
    ctx: Any = SimpleNamespace(deps=deps, last_attempt=True)

    assert json.loads(await toolset.memory_leases(ctx)) == []
    claimed = json.loads(await toolset.memory_claim_task(ctx, task_id=task.id, note="mine"))
    assert claimed["task_id"] == str(task.id)
    assert claimed["holder_agent_id"] == str(world.agent.id)
    assert claimed["status"] == "active"

    listed = json.loads(await toolset.memory_leases(ctx))
    assert [entry["lease_id"] for entry in listed] == [claimed["lease_id"]]

    beaten = json.loads(
        await toolset.memory_heartbeat(ctx, lease_id=uuid.UUID(claimed["lease_id"]))
    )
    assert beaten["expires_at"] >= claimed["expires_at"]

    refused = await toolset.memory_claim_task(ctx, task_id=task.id)
    assert refused.startswith("Refused") and "already claimed" in refused

    done = json.loads(
        await toolset.memory_release(
            ctx, lease_id=uuid.UUID(claimed["lease_id"]), outcome="completed", note="done"
        )
    )
    assert done["status"] == "completed" and done["ended_at"] is not None
    history = json.loads(await toolset.memory_leases(ctx, include_ended=True))
    assert [entry["status"] for entry in history] == ["completed"]

    updates = json.loads(await toolset.memory_updates(ctx))
    lease_changes = [c for c in updates["changes"] if c["kind"].startswith("lease.")]
    assert [c["kind"] for c in lease_changes] == ["lease.claimed", "lease.completed"]
    assert all(c["lease_id"] == claimed["lease_id"] for c in lease_changes)


async def test_reassign_conflicts_when_a_concurrent_claim_wins(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The insert losing the race after the old lease ended is a conflict,
    never a second active lease."""
    from app.services import shared_memory as service_module

    world = await _world(db)
    task = await _task(world)
    await world.service.claim_task(world.agent_actor, world.workspace.id, task.id)

    async def lost_race(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(service_module.repo, "try_create_lease", lost_race)
    with pytest.raises(ConflictError):
        await world.service.reassign_task(
            world.owner_actor,
            world.workspace.id,
            task.id,
            holder_kind="agent",
            holder_agent_id=world.other_agent.id,
        )


async def test_a_superseding_task_cannot_bypass_a_live_lease(db: AsyncSession) -> None:
    """The lease follows the task lineage, not one record version."""
    world = await _world(db)
    service = world.service
    task = await _task(world)
    lease = await service.claim_task(world.agent_actor, world.workspace.id, task.id)
    successor = await service.write_record(
        world.owner_actor,
        world.workspace.id,
        type_name="task",
        fields={"title": "Ship the thing", "state": "in_progress"},
        supersedes_id=task.id,
        base_version=task.version,
    )
    with pytest.raises(ConflictError) as refused:
        await service.claim_task(world.other_agent_actor, world.workspace.id, successor.id)
    assert (refused.value.details or {})["lease_id"] == str(lease.id)
    with pytest.raises(ConflictError):
        await service.reassign_task(
            world.owner_actor,
            world.workspace.id,
            successor.id,
            holder_kind="agent",
            holder_agent_id=world.other_agent.id,
        )
    # Once the lease ends, the successor is claimable.
    await service.release_lease(world.agent_actor, lease.id)
    claimed = await service.claim_task(world.other_agent_actor, world.workspace.id, successor.id)
    assert claimed.record_id == successor.id
    # And an expired ancestor lease is swept, not a permanent block.
    await _force_expire(db, claimed)
    third = await service.write_record(
        world.owner_actor,
        world.workspace.id,
        type_name="task",
        fields={"title": "Ship the thing", "state": "open"},
        supersedes_id=successor.id,
        base_version=successor.version,
    )
    reclaimed = await service.claim_task(world.agent_actor, world.workspace.id, third.id)
    assert reclaimed.record_id == third.id
    assert claimed.status == "expired"


async def test_claim_and_supersession_serialize_on_the_lineage(engine: AsyncEngine) -> None:
    """A claim and a supersession of one task cannot interleave into two
    holders: the supersession waits on the lineage lock, then the
    successor it creates is unclaimable while the lease lives."""
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as setup:
        world = await _world(setup)
        task = await _task(world)
        org_id, task_id, space_id = world.org.id, task.id, world.workspace.id
        owner_actor, agent_actor, other_actor = (
            world.owner_actor,
            world.agent_actor,
            world.other_agent_actor,
        )
        user_ids = [world.owner.id, world.member.id, world.outsider.id]
        await setup.commit()

    async def supersede() -> uuid.UUID:
        async with factory() as session:
            record = await SharedMemoryService(session).write_record(
                owner_actor,
                space_id,
                type_name="task",
                fields={"title": "Ship the thing", "state": "in_progress"},
                supersedes_id=task_id,
                base_version=1,
            )
            await session.commit()
            return record.id

    try:
        async with factory() as claim_session:
            lease = await SharedMemoryService(claim_session).claim_task(
                agent_actor, space_id, task_id
            )
            pending = asyncio.create_task(supersede())
            await asyncio.sleep(0.5)
            assert not pending.done(), "supersession must wait on the lineage lock"
            await claim_session.commit()
            successor_id = await asyncio.wait_for(pending, timeout=10)
        async with factory() as check:
            with pytest.raises(ConflictError):
                await SharedMemoryService(check).claim_task(other_actor, space_id, successor_id)
            await check.rollback()
        assert lease.status == "active"
    finally:
        async with factory() as cleanup:
            await cleanup.execute(delete(Organization).where(Organization.id == org_id))
            await cleanup.execute(delete(User).where(User.id.in_(user_ids)))
            await cleanup.commit()


async def test_lock_lineage_tolerates_a_missing_parent(db: AsyncSession) -> None:
    from app.db.models.shared_memory import MemoryRecord

    world = await _world(db)
    orphan = MemoryRecord(
        id=uuid.uuid4(),
        space_id=world.workspace.id,
        type_id=uuid.uuid4(),
        fields={},
        author_kind="user",
        supersedes_id=uuid.uuid4(),
    )
    await world.service._lock_lineage(orphan)
