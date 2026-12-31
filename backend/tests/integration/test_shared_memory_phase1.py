"""Shared Memory Phase 1 against a real database.

The guarantees under test are the intersections: a binding level capped by
the run audience's rights and never the publisher's, personal memory only
for its owner alone with the agent, an anonymous run reaching workspace
memory only through an explicit agent grant, and provenance on every
write. The tool loop runs over the same session the service tests use.
"""

import json
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.audience import RunAudience
from app.agents.capabilities.shared_memory import _toolset as toolset_module
from app.agents.capabilities.shared_memory._toolset import SharedMemoryToolset
from app.agents.deps import AgentDeps
from app.core.exceptions import (
    AlreadyExistsError,
    AuthorizationError,
    NotFoundError,
    ValidationError,
)
from app.db.models.agent import Agent
from app.db.models.organization import OrganizationMember
from app.repositories import shared_memory as repo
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
    db.add(agent)
    await db.flush()
    return SimpleNamespace(
        service=SharedMemoryService(db),
        org=org,
        owner=owner,
        member=member,
        outsider=outsider,
        agent=agent,
    )


def _run_actor(
    world: SimpleNamespace,
    *,
    cap: Any,
    audience_user_id: uuid.UUID | None,
    sole_listener: bool = True,
) -> MemoryActor:
    return MemoryActor(
        kind="agent",
        agent_id=world.agent.id,
        organization_id=world.org.id,
        run_id=RUN,
        conversation_id=CONVERSATION,
        binding_cap=cap,
        audience_user_id=audience_user_id,
        audience_sole_listener=sole_listener,
    )


def _user_actor(user_id: uuid.UUID, org_id: uuid.UUID) -> MemoryActor:
    return MemoryActor(kind="user", user_id=user_id, organization_id=org_id)


async def test_binding_level_intersects_the_audience_never_the_publisher(
    db: AsyncSession,
) -> None:
    world = await _world(db)
    service = world.service
    workspace = await service.ensure_workspace_space(
        organization_id=world.org.id, actor=_user_actor(world.owner.id, world.org.id)
    )

    read_run = _run_actor(world, cap="read", audience_user_id=world.member.id)
    assert await service.effective_level(read_run, workspace.id) == "read"
    with pytest.raises(AuthorizationError):
        await service.write_record(
            read_run,
            workspace.id,
            type_name="decision",
            fields={"question": "Ship?", "choice": "yes"},
        )

    write_run = _run_actor(world, cap="write", audience_user_id=world.member.id)
    assert await service.effective_level(write_run, workspace.id) == "write"
    record = await service.write_record(
        write_run,
        workspace.id,
        type_name="decision",
        fields={"question": "Ship?", "choice": "yes"},
        summary="decision: ship",
    )
    assert record.status == "current"
    assert record.author_agent_id == world.agent.id
    assert record.author_run_id == RUN
    assert record.source_kind == "conversation"
    assert record.source_id == str(CONVERSATION)

    # The org owner in the audience does not lift a write binding to admin:
    # a share proposed through it parks for approval, never lands direct.
    owner_run = _run_actor(world, cap="propose-share", audience_user_id=world.owner.id)
    assert await service.effective_level(owner_run, workspace.id) == "write"
    grant = await service.grant_access(
        owner_run, workspace.id, subject_kind="user", subject_user_id=world.outsider.id
    )
    assert grant.status == "proposed"
    assert grant.proposed_by_agent_id == world.agent.id

    # A plain write binding may not propose a share at all.
    with pytest.raises(AuthorizationError):
        await service.grant_access(
            write_run, workspace.id, subject_kind="user", subject_user_id=world.member.id
        )

    # An audience who is not a member brings no rights, publisher or not.
    outsider_run = _run_actor(world, cap="write", audience_user_id=world.outsider.id)
    assert await service.effective_level(outsider_run, workspace.id) is None


async def test_personal_memory_only_for_its_owner_alone(db: AsyncSession) -> None:
    world = await _world(db)
    service = world.service
    personal = await service.ensure_personal_space(
        organization_id=world.org.id, user_id=world.owner.id
    )

    owner_run = _run_actor(world, cap="write", audience_user_id=world.owner.id)
    assert await service.effective_level(owner_run, personal.id) == "write"
    proposed = await service.write_record(
        owner_run,
        personal.id,
        type_name="preference",
        fields={"key": "editor", "value": "vim"},
    )
    assert proposed.status == "proposed"

    room_run = _run_actor(world, cap="write", audience_user_id=world.owner.id, sole_listener=False)
    assert await service.effective_level(room_run, personal.id) is None
    with pytest.raises(AuthorizationError):
        await service.bound_space(room_run, organization_id=world.org.id, space_kind="personal")

    other_run = _run_actor(world, cap="write", audience_user_id=world.member.id)
    assert await service.effective_level(other_run, personal.id) is None

    bound = await service.bound_space(
        owner_run, organization_id=world.org.id, space_kind="personal"
    )
    assert bound.id == personal.id


async def test_anonymous_run_needs_an_explicit_agent_grant(db: AsyncSession) -> None:
    world = await _world(db)
    service = world.service
    anonymous = _run_actor(world, cap="write", audience_user_id=None, sole_listener=False)

    with pytest.raises(AuthorizationError):
        await service.bound_space(anonymous, organization_id=world.org.id, space_kind="workspace")
    workspace = await service.ensure_workspace_space(
        organization_id=world.org.id, actor=_user_actor(world.owner.id, world.org.id)
    )
    assert await service.effective_level(anonymous, workspace.id) is None

    # An org-subject grant does not carry an anonymous run; an agent grant does.
    await service.grant_access(
        _user_actor(world.owner.id, world.org.id),
        workspace.id,
        subject_kind="org",
        subject_organization_id=world.org.id,
        level="write",
    )
    assert await service.effective_level(anonymous, workspace.id) is None
    await service.grant_access(
        _user_actor(world.owner.id, world.org.id),
        workspace.id,
        subject_kind="agent",
        subject_agent_id=world.agent.id,
        level="read",
    )
    assert await service.effective_level(anonymous, workspace.id) == "read"
    with pytest.raises(AuthorizationError):
        await service.write_record(
            anonymous,
            workspace.id,
            type_name="status",
            fields={"subject": "deploy", "state": "done"},
        )


async def test_duplicate_grants_and_the_partial_unique_index(db: AsyncSession) -> None:
    world = await _world(db)
    service = world.service
    workspace = await service.ensure_workspace_space(
        organization_id=world.org.id, actor=_user_actor(world.owner.id, world.org.id)
    )
    owner = _user_actor(world.owner.id, world.org.id)
    share_run = _run_actor(world, cap="propose-share", audience_user_id=world.member.id)

    proposed = await service.grant_access(
        share_run, workspace.id, subject_kind="user", subject_user_id=world.outsider.id
    )
    assert proposed.status == "proposed"
    with pytest.raises(AlreadyExistsError):
        await service.grant_access(
            share_run, workspace.id, subject_kind="user", subject_user_id=world.outsider.id
        )
    grants = await service.list_grants(owner, workspace.id)
    assert [grant.status for grant in grants] == ["proposed"]

    # An expired grant is revoked by the service before a re-grant, so the
    # index admits the new row.
    expired = await service.grant_access(
        owner,
        workspace.id,
        subject_kind="user",
        subject_user_id=world.member.id,
        expires_at=datetime.now(UTC) - timedelta(days=1),
    )
    renewed = await service.grant_access(
        owner, workspace.id, subject_kind="user", subject_user_id=world.member.id
    )
    assert renewed.status == "active"
    assert (await repo.get_grant(db, expired.id)).status == "revoked"

    # The database itself refuses a second live-or-proposed grant.
    async with db.begin_nested():
        with pytest.raises(IntegrityError):
            await repo.create_grant(
                db,
                space_id=workspace.id,
                subject_kind="user",
                subject_user_id=world.member.id,
                level="read",
                status="active",
            )


async def test_query_records_and_file_provenance(db: AsyncSession) -> None:
    world = await _world(db)
    service = world.service
    workspace = await service.ensure_workspace_space(
        organization_id=world.org.id, actor=_user_actor(world.owner.id, world.org.id)
    )
    write_run = _run_actor(world, cap="write", audience_user_id=world.member.id)
    await service.write_record(
        write_run,
        workspace.id,
        type_name="decision",
        fields={"question": "Ship Friday?", "choice": "yes"},
    )
    await service.write_record(
        write_run,
        workspace.id,
        type_name="status",
        fields={"subject": "deploy", "state": "green"},
    )
    assert len(await service.query_records(write_run, workspace.id)) == 2
    by_type = await service.query_records(write_run, workspace.id, type_name="decision")
    assert [record.fields["choice"] for record in by_type] == ["yes"]
    by_text = await service.query_records(write_run, workspace.id, text="FRIDAY")
    assert len(by_text) == 1
    assert await service.query_records(write_run, workspace.id, text="absent") == []
    newest = await service.query_records(write_run, workspace.id, limit=1)
    assert [record.fields["subject"] for record in newest] == ["deploy"]

    memory_file = await service.write_file(
        write_run, workspace.id, path="handoffs/plan.md", content_text="# Plan"
    )
    assert memory_file.author_run_id == RUN
    assert memory_file.source_kind == "conversation"
    assert memory_file.source_id == str(CONVERSATION)
    changes, _cursor = await service.list_changes(write_run, workspace.id)
    file_change = next(change for change in changes if change.kind == "file.written")
    assert file_change.actor_run_id == RUN
    assert file_change.conversation_id == CONVERSATION


@pytest.fixture
def own_session(monkeypatch: pytest.MonkeyPatch, db: AsyncSession) -> None:
    @asynccontextmanager
    async def reuse() -> Any:
        yield db

    monkeypatch.setattr(toolset_module, "get_db_context", reuse)


def _tool_ctx(world: SimpleNamespace, audience: RunAudience) -> Any:
    deps = AgentDeps(
        organization_id=world.org.id,
        agent_id=world.agent.id,
        run_id=RUN,
        conversation_id=CONVERSATION,
        audience=audience,
    )
    return SimpleNamespace(deps=deps, last_attempt=True)


async def test_the_tool_loop_end_to_end(db: AsyncSession, own_session: None) -> None:
    world = await _world(db)
    toolset = SharedMemoryToolset(workspace_level="write+propose-share", personal_level="write")
    ctx = _tool_ctx(world, RunAudience(user_id=world.owner.id))

    catalog = json.loads(await toolset.memory_catalog(ctx))
    assert catalog["space"] == "workspace"
    assert catalog["level"] == "write"
    assert {entry["name"] for entry in catalog["types"]} >= {"decision", "preference"}

    recorded = json.loads(
        await toolset.memory_record(
            ctx,
            type_name="decision",
            fields={"question": "Ship?", "choice": "yes"},
            summary="decision: ship",
        )
    )
    assert recorded["status"] == "current"
    assert recorded["run_id"] == str(RUN)
    assert recorded["source"] == str(CONVERSATION)

    queried = json.loads(await toolset.memory_query(ctx, type_name="decision", text="ship"))
    assert [entry["id"] for entry in queried] == [recorded["id"]]

    updates = json.loads(await toolset.memory_updates(ctx, since_cursor=0))
    assert updates["next_cursor"] >= 2
    assert any(change["kind"] == "record.created" for change in updates["changes"])
    caught_up = json.loads(await toolset.memory_updates(ctx, since_cursor=updates["next_cursor"]))
    assert caught_up["changes"] == []

    written = json.loads(
        await toolset.memory_write_file(ctx, path="handoffs/plan.md", content="# Plan")
    )
    assert written["status"] == "current"
    read = json.loads(await toolset.memory_read_file(ctx, path="handoffs/plan.md"))
    assert read["content"] == "# Plan"
    assert read["run_id"] == str(RUN)

    personal = json.loads(
        await toolset.memory_record(
            ctx,
            type_name="preference",
            fields={"key": "editor", "value": "vim"},
            space="personal",
        )
    )
    assert personal["status"] == "proposed"

    shared = json.loads(
        await toolset.memory_share(ctx, subject_kind="user", subject_id=str(world.outsider.id))
    )
    assert shared["status"] == "proposed"


async def test_tools_in_a_room_and_anonymously(db: AsyncSession, own_session: None) -> None:
    world = await _world(db)
    toolset = SharedMemoryToolset(workspace_level="write", personal_level="write")

    room_ctx = _tool_ctx(world, RunAudience(user_id=world.member.id, room_key="room:slack:C1"))
    assert "Personal memory stays out" in await toolset.memory_catalog(room_ctx, space="personal")
    recorded = json.loads(
        await toolset.memory_record(
            room_ctx,
            type_name="status",
            fields={"subject": "deploy", "state": "green"},
        )
    )
    assert recorded["status"] == "current"

    anonymous_ctx = _tool_ctx(world, RunAudience())
    refused = await toolset.memory_catalog(anonymous_ctx)
    assert refused.startswith("Refused")


async def test_update_checkpoints_are_bound_to_their_space(
    db: AsyncSession, own_session: None
) -> None:
    """A cursor from another space resyncs explicitly, never silently skips."""

    world = await _world(db)
    service = world.service
    owner = _user_actor(world.owner.id, world.org.id)
    workspace = await service.ensure_workspace_space(organization_id=world.org.id, actor=owner)
    personal = await service.ensure_personal_space(
        organization_id=world.org.id, user_id=world.owner.id
    )
    write_run = _run_actor(world, cap="write", audience_user_id=world.member.id)
    for index in range(3):
        await service.write_record(
            write_run,
            workspace.id,
            type_name="status",
            fields={"subject": f"job-{index}", "state": "done"},
        )

    # Same-space pagination, then a valid empty poll at the head.
    first, cursor = await service.list_changes(
        write_run, workspace.id, since_cursor=0, limit=2, checkpoint_space_id=workspace.id
    )
    assert len(first) == 2
    rest, head = await service.list_changes(
        write_run, workspace.id, since_cursor=cursor, checkpoint_space_id=workspace.id
    )
    assert rest and head == workspace.next_cursor
    empty, same = await service.list_changes(
        write_run, workspace.id, since_cursor=head, checkpoint_space_id=workspace.id
    )
    assert empty == [] and same == head

    # Wrong-space checkpoint, in range and ahead: explicit resync, no skip.
    for bad_cursor in (1, head + 50):
        with pytest.raises(ValidationError) as caught:
            await service.list_changes(
                write_run,
                workspace.id,
                since_cursor=bad_cursor,
                checkpoint_space_id=personal.id,
            )
        assert caught.value.details["resync_required"] is True
        assert caught.value.details["reason"] == "wrong_space"
        assert caught.value.details["space_id"] == str(workspace.id)

    # A future cursor for the right space resyncs too.
    with pytest.raises(ValidationError) as caught:
        await service.list_changes(
            write_run,
            workspace.id,
            since_cursor=head + 1,
            checkpoint_space_id=workspace.id,
        )
    assert caught.value.details["reason"] == "cursor_ahead"
    assert caught.value.details["head_cursor"] == head

    # The read check precedes any resync metadata.
    anonymous = _run_actor(world, cap="read", audience_user_id=None, sole_listener=False)
    with pytest.raises(AuthorizationError):
        await service.list_changes(
            anonymous,
            workspace.id,
            since_cursor=head + 50,
            checkpoint_space_id=personal.id,
        )

    # Through the tool: the pair round-trips, a wrong pair resyncs as JSON.
    toolset = SharedMemoryToolset(workspace_level="write", personal_level="write")
    ctx = _tool_ctx(world, RunAudience(user_id=world.owner.id))
    page = json.loads(await toolset.memory_updates(ctx, since_cursor=0, limit=2))
    assert page["space_id"] == str(workspace.id)
    caught_up = json.loads(
        await toolset.memory_updates(
            ctx,
            since_cursor=page["next_cursor"],
            checkpoint_space_id=uuid.UUID(page["space_id"]),
        )
    )
    assert caught_up["next_cursor"] == head
    resync = json.loads(
        await toolset.memory_updates(ctx, since_cursor=1, checkpoint_space_id=personal.id)
    )
    assert resync["resync_required"] is True
    assert resync["reason"] == "wrong_space"
    assert resync["changes"] == []
    ahead = json.loads(
        await toolset.memory_updates(ctx, since_cursor=head + 10, checkpoint_space_id=workspace.id)
    )
    assert ahead["resync_required"] is True
    assert ahead["reason"] == "cursor_ahead"

    # A bare positive cursor, the old contract, resyncs as checkpoint_missing
    # even when it is in range for this space.
    omitted = json.loads(await toolset.memory_updates(ctx, since_cursor=1))
    assert omitted["resync_required"] is True
    assert omitted["reason"] == "checkpoint_missing"
    assert omitted["changes"] == []

    # Zero with no checkpoint is the valid start.
    start = json.loads(await toolset.memory_updates(ctx, since_cursor=0, limit=1))
    assert start["space_id"] == str(workspace.id)
    assert len(start["changes"]) == 1

    # A denied caller gets no resync metadata, checkpoint or not.
    anonymous_ctx = _tool_ctx(world, RunAudience())
    denied = await toolset.memory_updates(anonymous_ctx, since_cursor=1)
    assert denied.startswith("Refused")
    assert "resync" not in denied
    assert str(workspace.id) not in denied


async def test_coverage_edges_of_query_grants_and_levels(
    db: AsyncSession, own_session: None
) -> None:
    world = await _world(db)
    service = world.service
    owner = _user_actor(world.owner.id, world.org.id)
    workspace = await service.ensure_workspace_space(organization_id=world.org.id, actor=owner)
    personal = await service.ensure_personal_space(
        organization_id=world.org.id, user_id=world.owner.id
    )

    # Querying a type the space does not hold is a named refusal.
    with pytest.raises(NotFoundError):
        await service.query_records(owner, workspace.id, type_name="nope")

    # A revoked grant does not block re-granting the same subject.
    grant = await service.grant_access(
        owner,
        workspace.id,
        subject_kind="user",
        subject_user_id=world.member.id,
        level="read",
    )
    await service.revoke_grant(owner, grant.id)
    again = await service.grant_access(
        owner,
        workspace.id,
        subject_kind="user",
        subject_user_id=world.member.id,
        level="read",
    )
    assert again.status == "active"

    # An uncapped agent actor naming a member audience gains no member
    # rights on a personal space.
    uncapped = MemoryActor(
        kind="agent",
        organization_id=world.org.id,
        agent_id=world.agent.id,
        audience_user_id=world.member.id,
    )
    assert await service.effective_level(uncapped, personal.id) is None

    # A long file reads back truncated at the cap, marked as such.
    toolset = SharedMemoryToolset(workspace_level="write")
    ctx = _tool_ctx(world, RunAudience(user_id=world.owner.id))
    await toolset.memory_write_file(ctx, path="long.md", content="x" * 21_000)
    read = json.loads(await toolset.memory_read_file(ctx, path="long.md"))
    assert read["truncated"] is True
    assert len(read["content"]) == 20_000
