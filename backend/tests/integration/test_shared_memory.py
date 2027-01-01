"""Shared Memory Phase 0 against a real database.

The guarantees under test are the refusals: a personal space nobody else can
read, an agent write that parks as a proposal there but lands directly in
the workspace, a stale-base write that conflicts instead of overwriting, a
credential-shaped value that never lands, and a cross-org grant that is the
only way across tenants.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    AlreadyExistsError,
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.db.models.agent import Agent
from app.db.models.group import Group, GroupMember
from app.db.models.organization import OrganizationMember
from app.repositories import shared_memory as repo
from app.services.shared_memory import MemoryActor, SharedMemoryService
from tests.integration.virtual_table_support import make_org, make_user

pytestmark = pytest.mark.anyio


async def _world(db: AsyncSession):
    owner = await make_user(db)
    org = await make_org(db, owner=owner)
    member = await make_user(db)
    db.add(
        OrganizationMember(
            id=uuid.uuid4(), organization_id=org.id, user_id=member.id, role="member"
        )
    )
    outsider = await make_user(db)
    other_org = await make_org(db, owner=outsider)
    agent = Agent(
        id=uuid.uuid4(), organization_id=org.id, slug=f"a-{uuid.uuid4().hex[:8]}", name="Agent"
    )
    db.add(agent)
    await db.flush()
    service = SharedMemoryService(db)
    actors = {
        "owner": MemoryActor(kind="user", user_id=owner.id, organization_id=org.id),
        "member": MemoryActor(kind="user", user_id=member.id, organization_id=org.id),
        "outsider": MemoryActor(kind="user", user_id=outsider.id, organization_id=other_org.id),
        "agent": MemoryActor(kind="agent", agent_id=agent.id, organization_id=org.id),
        "external": MemoryActor(
            kind="external", external_client_id="ext-1", organization_id=other_org.id
        ),
    }
    return service, org, other_org, owner, member, outsider, agent, actors


async def test_personal_and_workspace_spaces_are_lazy_seeded_and_idempotent(
    db: AsyncSession,
) -> None:
    service, org, _other, owner, _member, _outsider, _agent, actors = await _world(db)
    personal = await service.ensure_personal_space(organization_id=org.id, user_id=owner.id)
    again = await service.ensure_personal_space(organization_id=org.id, user_id=owner.id)
    assert again.id == personal.id
    assert personal.owner_kind == "user" and personal.visibility == "private"
    types = await service.list_types(actors["owner"], personal.id)
    assert [t.name for t in types] == [
        "claim",
        "decision",
        "handoff",
        "preference",
        "status",
        "task",
    ]
    assert all(t.builtin and t.status == "active" for t in types)

    workspace = await service.ensure_workspace_space(organization_id=org.id, actor=actors["owner"])
    assert (
        await service.ensure_workspace_space(organization_id=org.id, actor=actors["member"])
    ).id == workspace.id
    assert workspace.owner_kind == "org" and workspace.owner_user_id is None

    with pytest.raises(AuthorizationError):
        await service.ensure_personal_space(
            organization_id=org.id, user_id=actors["outsider"].user_id
        )
    with pytest.raises(AuthorizationError):
        await service.ensure_workspace_space(organization_id=org.id, actor=actors["agent"])
    with pytest.raises(NotFoundError):
        await service.get_space(actors["owner"], uuid.uuid4())
    assert (await service.get_space(actors["member"], workspace.id)).id == workspace.id
    with pytest.raises(AuthorizationError):
        await service.get_space(actors["member"], personal.id)
    with pytest.raises(AuthorizationError):
        await service.get_space(actors["outsider"], workspace.id)


async def test_records_supersede_conflict_propose_and_validate(db: AsyncSession) -> None:
    service, org, _other, owner, _member, _outsider, agent, actors = await _world(db)
    personal = await service.ensure_personal_space(organization_id=org.id, user_id=owner.id)
    workspace = await service.ensure_workspace_space(organization_id=org.id, actor=actors["owner"])

    first = await service.write_record(
        actors["owner"],
        personal.id,
        type_name="decision",
        fields={"question": "Ship?", "choice": "yes"},
    )
    assert first.status == "current" and first.version == 1 and first.confirmed_at is not None
    second = await service.write_record(
        actors["owner"],
        personal.id,
        type_name="decision",
        fields={"question": "Ship?", "choice": "not yet"},
        supersedes_id=first.id,
        base_version=1,
    )
    assert second.status == "current" and second.version == 2
    assert (await service.get_record(actors["owner"], first.id)).status == "superseded"

    stale = await service.write_record(
        actors["owner"],
        personal.id,
        type_name="decision",
        fields={"question": "Ship?", "choice": "maybe"},
        supersedes_id=second.id,
        base_version=1,
    )
    assert stale.status == "conflict"
    assert (await service.get_record(actors["owner"], second.id)).status == "current"
    approved = await service.approve_record(actors["owner"], stale.id)
    assert approved.status == "current"
    assert (await service.get_record(actors["owner"], second.id)).status == "superseded"

    # An agent with a write grant still only proposes into a personal space.
    await service.grant_access(
        actors["owner"],
        personal.id,
        subject_kind="agent",
        subject_agent_id=agent.id,
        level="write",
    )
    proposed = await service.write_record(
        actors["agent"],
        personal.id,
        type_name="preference",
        fields={"key": "tone", "value": "short"},
    )
    assert proposed.status == "proposed"
    assert [r.id for r in await service.list_records(actors["agent"], personal.id)] == [approved.id]
    assert proposed.id in [
        r.id
        for r in await service.list_records(
            actors["owner"], personal.id, include_pending=True, type_name="preference"
        )
    ]
    assert (await service.get_record(actors["agent"], proposed.id)).id == proposed.id
    # A member with no grant on the personal space is refused outright.
    with pytest.raises(AuthorizationError):
        await service.get_record(actors["member"], proposed.id)
    rejected = await service.reject_record(actors["owner"], proposed.id)
    assert rejected.status == "rejected"
    with pytest.raises(ConflictError):
        await service.reject_record(actors["owner"], proposed.id)
    with pytest.raises(ConflictError):
        await service.approve_record(actors["owner"], approved.id)

    # The same agent writes directly in the workspace once granted.
    await service.grant_access(
        actors["owner"],
        workspace.id,
        subject_kind="agent",
        subject_agent_id=agent.id,
        level="write",
    )
    direct = await service.write_record(
        actors["agent"],
        workspace.id,
        type_name="status",
        fields={"subject": "deploy", "state": "held"},
    )
    assert direct.status == "current"
    member_record = await service.write_record(
        actors["member"],
        workspace.id,
        type_name="handoff",
        fields={"from": "a", "to": "b", "state": "open"},
    )
    assert member_record.status == "current"

    with pytest.raises(ValidationError):
        await service.write_record(
            actors["owner"], personal.id, type_name="decision", fields={"question": "only"}
        )
    with pytest.raises(NotFoundError):
        await service.write_record(actors["owner"], personal.id, type_name="nope", fields={})
    with pytest.raises(ValidationError):
        await service.write_record(
            actors["owner"],
            personal.id,
            type_name="decision",
            fields={"question": "q", "choice": "c"},
            supersedes_id=approved.id,
        )
    with pytest.raises(ValidationError):
        await service.write_record(
            actors["owner"],
            personal.id,
            type_name="status",
            fields={"subject": "s", "state": "x"},
            supersedes_id=approved.id,
            base_version=approved.version,
        )
    with pytest.raises(NotFoundError):
        await service.write_record(
            actors["owner"],
            personal.id,
            type_name="decision",
            fields={"question": "q", "choice": "c"},
            supersedes_id=direct.id,
            base_version=1,
        )
    with pytest.raises(NotFoundError):
        await service.list_records(actors["owner"], personal.id, type_name="nope")
    with pytest.raises(NotFoundError):
        await service.get_record(actors["owner"], uuid.uuid4())

    retracted = await service.retract_record(actors["owner"], approved.id)
    assert retracted.status == "retracted"
    with pytest.raises(ConflictError):
        await service.retract_record(actors["owner"], approved.id)
    with pytest.raises(NotFoundError):
        await service.approve_record(actors["owner"], uuid.uuid4())
    with pytest.raises(NotFoundError):
        await service.reject_record(actors["owner"], uuid.uuid4())
    with pytest.raises(NotFoundError):
        await service.retract_record(actors["owner"], uuid.uuid4())


async def test_credential_shaped_values_never_land(db: AsyncSession) -> None:
    service, org, _other, owner, _m, _o, _agent, actors = await _world(db)
    personal = await service.ensure_personal_space(organization_id=org.id, user_id=owner.id)
    with pytest.raises(ValidationError):
        await service.write_record(
            actors["owner"],
            personal.id,
            type_name="preference",
            fields={"key": "api", "value": "sk-" + "a" * 32},
        )
    with pytest.raises(ValidationError):
        await service.write_file(
            actors["owner"],
            personal.id,
            path="notes.md",
            content_text="token=supersecretvalue123",
        )
    assert await service.list_records(actors["owner"], personal.id) == []
    assert await service.list_files(actors["owner"], personal.id) == []


async def test_types_members_create_agents_propose(db: AsyncSession) -> None:
    service, org, _other, owner, _m, _o, agent, actors = await _world(db)
    workspace = await service.ensure_workspace_space(organization_id=org.id, actor=actors["owner"])
    created = await service.create_type(
        actors["member"],
        workspace.id,
        name="metric-x",
        base_kind="metric",
        json_schema={
            "type": "object",
            "properties": {"value": {"type": "number"}},
            "required": ["value"],
        },
    )
    assert created.status == "active"
    record = await service.write_record(
        actors["member"], workspace.id, type_name="metric-x", fields={"value": 3}
    )
    assert record.schema_version == 1

    await service.grant_access(
        actors["owner"],
        workspace.id,
        subject_kind="agent",
        subject_agent_id=agent.id,
        level="propose",
    )
    proposed = await service.create_type(actors["agent"], workspace.id, name="agent-type")
    assert proposed.status == "proposed"
    assert proposed.id not in [
        t.id for t in await service.list_types(actors["member"], workspace.id)
    ]
    assert proposed.id in [t.id for t in await service.list_types(actors["agent"], workspace.id)]
    with pytest.raises(NotFoundError):
        await service.write_record(actors["owner"], workspace.id, type_name="agent-type", fields={})
    approved = await service.approve_type(actors["owner"], proposed.id)
    assert approved.status == "active"
    with pytest.raises(ConflictError):
        await service.approve_type(actors["owner"], proposed.id)
    archived = await service.archive_type(actors["owner"], proposed.id)
    assert archived.status == "archived"
    with pytest.raises(ConflictError):
        await service.archive_type(actors["owner"], proposed.id)
    with pytest.raises(NotFoundError):
        await service.approve_type(actors["owner"], uuid.uuid4())
    with pytest.raises(NotFoundError):
        await service.archive_type(actors["owner"], uuid.uuid4())

    with pytest.raises(ValidationError):
        await service.create_type(actors["owner"], workspace.id, name="Bad Name")
    with pytest.raises(ValidationError):
        await service.create_type(actors["owner"], workspace.id, name="ok", base_kind="nope")
    with pytest.raises(ValidationError):
        await service.create_type(
            actors["owner"],
            workspace.id,
            name="bad-schema",
            json_schema={"type": "nope-type"},
        )
    with pytest.raises(AlreadyExistsError):
        await service.create_type(actors["owner"], workspace.id, name="decision")


async def test_files_version_propose_conflict_and_retract(db: AsyncSession) -> None:
    service, org, _other, owner, _m, _o, agent, actors = await _world(db)
    personal = await service.ensure_personal_space(organization_id=org.id, user_id=owner.id)
    first = await service.write_file(
        actors["owner"], personal.id, path="notes/today.md", content_text="one"
    )
    assert first.status == "current" and first.size == 3
    second = await service.write_file(
        actors["owner"],
        personal.id,
        path="notes/today.md",
        content_text="two!",
        base_version=1,
    )
    assert second.version == 2
    assert (
        await service.read_file(actors["owner"], personal.id, path="notes/today.md")
    ).id == second.id
    conflict = await service.write_file(
        actors["owner"],
        personal.id,
        path="notes/today.md",
        content_text="three",
        base_version=1,
    )
    assert conflict.status == "conflict"
    approved = await service.approve_file(actors["owner"], conflict.id)
    assert approved.status == "current"
    with pytest.raises(ConflictError):
        await service.approve_file(actors["owner"], conflict.id)

    await service.grant_access(
        actors["owner"],
        personal.id,
        subject_kind="agent",
        subject_agent_id=agent.id,
        level="write",
    )
    proposed = await service.write_file(
        actors["agent"], personal.id, path="agent.md", content_text="draft"
    )
    assert proposed.status == "proposed"
    assert proposed.id in [
        f.id for f in await service.list_files(actors["owner"], personal.id, include_pending=True)
    ]
    rejected = await service.reject_file(actors["owner"], proposed.id)
    assert rejected.status == "rejected"
    with pytest.raises(ConflictError):
        await service.reject_file(actors["owner"], proposed.id)

    stored = await service.write_file(
        actors["owner"],
        personal.id,
        path="blob.bin",
        storage_path="memory/blob.bin",
        content_type="application/octet-stream",
        size=10,
    )
    assert stored.size == 10
    retracted = await service.retract_file(actors["owner"], stored.id)
    assert retracted.status == "retracted"
    with pytest.raises(ConflictError):
        await service.retract_file(actors["owner"], stored.id)
    with pytest.raises(NotFoundError):
        await service.read_file(actors["owner"], personal.id, path="missing.md")
    with pytest.raises(NotFoundError):
        await service.approve_file(actors["owner"], uuid.uuid4())
    with pytest.raises(NotFoundError):
        await service.reject_file(actors["owner"], uuid.uuid4())
    with pytest.raises(NotFoundError):
        await service.retract_file(actors["owner"], uuid.uuid4())

    with pytest.raises(ValidationError):
        await service.write_file(
            actors["owner"], personal.id, path="../escape.md", content_text="x"
        )
    with pytest.raises(ValidationError):
        await service.write_file(
            actors["owner"], personal.id, path="both.md", content_text="x", storage_path="y"
        )
    with pytest.raises(ValidationError):
        await service.write_file(
            actors["owner"], personal.id, path="notes/today.md", content_text="no base"
        )


async def test_grants_cross_org_expiry_propose_share_and_revoke(db: AsyncSession) -> None:
    service, org, other_org, owner, member, outsider, agent, actors = await _world(db)
    personal = await service.ensure_personal_space(organization_id=org.id, user_id=owner.id)
    await service.write_record(
        actors["owner"],
        personal.id,
        type_name="status",
        fields={"subject": "s", "state": "open"},
    )
    with pytest.raises(AuthorizationError):
        await service.list_records(actors["outsider"], personal.id)

    cross = await service.grant_access(
        actors["owner"],
        personal.id,
        subject_kind="org",
        subject_organization_id=other_org.id,
        level="read",
    )
    assert cross.status == "active" and cross.expires_at is not None
    assert cross.expires_at > datetime.now(UTC) + timedelta(days=89)
    assert len(await service.list_records(actors["outsider"], personal.id)) == 1
    assert len(await service.list_records(actors["external"], personal.id)) == 1
    with pytest.raises(AlreadyExistsError):
        await service.grant_access(
            actors["owner"],
            personal.id,
            subject_kind="org",
            subject_organization_id=other_org.id,
            level="write",
        )
    revoked = await service.revoke_grant(actors["owner"], cross.id)
    assert revoked.status == "revoked"
    with pytest.raises(ConflictError):
        await service.revoke_grant(actors["owner"], cross.id)
    with pytest.raises(AuthorizationError):
        await service.list_records(actors["outsider"], personal.id)

    # An agent proposes a share; only the owner makes it live.
    await service.grant_access(
        actors["owner"],
        personal.id,
        subject_kind="agent",
        subject_agent_id=agent.id,
        level="propose",
    )
    proposed = await service.grant_access(
        actors["agent"],
        personal.id,
        subject_kind="user",
        subject_user_id=outsider.id,
        level="read",
    )
    assert proposed.status == "proposed"
    with pytest.raises(AuthorizationError):
        await service.list_records(actors["outsider"], personal.id)
    approved = await service.approve_grant(actors["owner"], proposed.id)
    assert approved.status == "active"
    assert len(await service.list_records(actors["outsider"], personal.id)) == 1
    with pytest.raises(ConflictError):
        await service.approve_grant(actors["owner"], proposed.id)
    with pytest.raises(NotFoundError):
        await service.approve_grant(actors["owner"], uuid.uuid4())
    with pytest.raises(NotFoundError):
        await service.revoke_grant(actors["owner"], uuid.uuid4())

    # Group and external subjects, and an expired grant that grants nothing.
    group = Group(id=uuid.uuid4(), organization_id=org.id, name="Finance")
    db.add(group)
    await db.flush()
    db.add(GroupMember(id=uuid.uuid4(), group_id=group.id, user_id=member.id))
    await db.flush()
    await service.grant_access(
        actors["owner"],
        personal.id,
        subject_kind="group",
        subject_group_id=group.id,
        level="read",
    )
    assert len(await service.list_records(actors["member"], personal.id)) == 1
    expired = await service.grant_access(
        actors["owner"],
        personal.id,
        subject_kind="external",
        external_client_id="ext-1",
        level="read",
        expires_at=datetime.now(UTC) - timedelta(days=1),
    )
    assert not repo.grant_is_live(expired)
    with pytest.raises(AuthorizationError):
        await service.list_records(actors["external"], personal.id)

    grants = await service.list_grants(actors["owner"], personal.id)
    assert {g.subject_kind for g in grants} == {"agent", "user", "group", "external"}
    with pytest.raises(AuthorizationError):
        await service.list_grants(actors["member"], personal.id)
    with pytest.raises(ValidationError):
        await service.grant_access(actors["owner"], personal.id, subject_kind="user")
    with pytest.raises(ValidationError):
        await service.grant_access(
            actors["owner"],
            personal.id,
            subject_kind="user",
            subject_user_id=member.id,
            subject_agent_id=agent.id,
        )
    with pytest.raises(ValidationError):
        await service.grant_access(
            actors["owner"],
            personal.id,
            subject_kind="user",
            subject_user_id=uuid.uuid4(),
            level="owner",  # type: ignore[arg-type]
        )


async def test_change_feed_cursor_is_per_space_and_ordered(db: AsyncSession) -> None:
    service, org, _other, owner, _m, _o, _agent, actors = await _world(db)
    personal = await service.ensure_personal_space(organization_id=org.id, user_id=owner.id)
    workspace = await service.ensure_workspace_space(organization_id=org.id, actor=actors["owner"])
    await service.write_record(
        actors["owner"],
        personal.id,
        type_name="status",
        fields={"subject": "a", "state": "open"},
    )
    await service.write_record(
        actors["owner"],
        workspace.id,
        type_name="status",
        fields={"subject": "b", "state": "open"},
    )
    changes, cursor = await service.list_changes(actors["owner"], personal.id)
    assert [c.kind for c in changes] == ["space.created", "record.created"]
    assert [c.cursor for c in changes] == [1, 2] and cursor == 2
    empty, same = await service.list_changes(actors["owner"], personal.id, since_cursor=cursor)
    assert empty == [] and same == cursor
    first_page, page_cursor = await service.list_changes(
        actors["owner"], personal.id, since_cursor=-5, limit=1
    )
    assert len(first_page) == 1 and page_cursor == 1
    workspace_changes, _ = await service.list_changes(actors["owner"], workspace.id)
    assert [c.cursor for c in workspace_changes] == [1, 2]
    with pytest.raises(AuthorizationError):
        await service.list_changes(actors["outsider"], personal.id)


async def test_actor_validation_and_repr(db: AsyncSession) -> None:
    with pytest.raises(ValidationError):
        MemoryActor(kind="user")
    with pytest.raises(ValidationError):
        MemoryActor(kind="agent")
    with pytest.raises(ValidationError):
        MemoryActor(kind="external")
    service, org, _other, owner, _m, _o, _agent, actors = await _world(db)
    personal = await service.ensure_personal_space(organization_id=org.id, user_id=owner.id)
    record = await service.write_record(
        actors["owner"],
        personal.id,
        type_name="claim",
        fields={"statement": "the sky is blue"},
        claim_id=uuid.uuid4(),
        source_kind="claim_promotion",
    )
    assert "MemorySpace" in repr(personal)
    assert "MemoryRecord" in repr(record)
    types = await service.list_types(actors["owner"], personal.id)
    assert "MemoryType" in repr(types[0])
    memory_file = await service.write_file(
        actors["owner"], personal.id, path="a.md", content_text="x"
    )
    assert "MemoryFile" in repr(memory_file)
    grant = await service.grant_access(
        actors["owner"],
        personal.id,
        subject_kind="external",
        external_client_id="ext-9",
        level="read",
    )
    assert "MemoryGrant" in repr(grant)
    changes, _ = await service.list_changes(actors["owner"], personal.id)
    assert "MemoryChange" in repr(changes[0])
    assert not repo.grant_is_live(grant.__class__(status="revoked"))


async def test_approving_a_conflict_whose_head_moved_is_refused(db: AsyncSession) -> None:
    service, org, _other, owner, _m, _o, _agent, actors = await _world(db)
    personal = await service.ensure_personal_space(organization_id=org.id, user_id=owner.id)
    first = await service.write_record(
        actors["owner"],
        personal.id,
        type_name="status",
        fields={"subject": "s", "state": "one"},
    )
    conflict = await service.write_record(
        actors["owner"],
        personal.id,
        type_name="status",
        fields={"subject": "s", "state": "stale"},
        supersedes_id=first.id,
        base_version=99,
    )
    assert conflict.status == "conflict"
    await service.write_record(
        actors["owner"],
        personal.id,
        type_name="status",
        fields={"subject": "s", "state": "two"},
        supersedes_id=first.id,
        base_version=1,
    )
    with pytest.raises(ConflictError):
        await service.approve_record(actors["owner"], conflict.id)

    file_first = await service.write_file(
        actors["owner"], personal.id, path="x.md", content_text="one"
    )
    file_conflict = await service.write_file(
        actors["owner"], personal.id, path="x.md", content_text="stale", base_version=99
    )
    assert file_conflict.status == "conflict" and file_first.version == 1
    await service.write_file(
        actors["owner"], personal.id, path="x.md", content_text="two", base_version=1
    )
    with pytest.raises(ConflictError):
        await service.approve_file(actors["owner"], file_conflict.id)


async def test_pending_visibility_and_propose_only_writes(db: AsyncSession) -> None:
    service, org, _other, owner, member, _outsider, agent, actors = await _world(db)
    personal = await service.ensure_personal_space(organization_id=org.id, user_id=owner.id)
    workspace = await service.ensure_workspace_space(organization_id=org.id, actor=actors["owner"])
    await service.grant_access(
        actors["owner"],
        personal.id,
        subject_kind="agent",
        subject_agent_id=agent.id,
        level="write",
    )
    proposed = await service.write_record(
        actors["agent"],
        personal.id,
        type_name="status",
        fields={"subject": "s", "state": "draft"},
    )
    assert proposed.status == "proposed" and proposed.supersedes_id is None
    # A read grantee who is neither admin nor author cannot see the proposal.
    await service.grant_access(
        actors["owner"],
        personal.id,
        subject_kind="user",
        subject_user_id=member.id,
        level="read",
    )
    with pytest.raises(NotFoundError):
        await service.get_record(actors["member"], proposed.id)
    approved = await service.approve_record(actors["owner"], proposed.id)
    assert approved.status == "current"

    proposed_file = await service.write_file(
        actors["agent"], personal.id, path="draft.md", content_text="draft"
    )
    assert proposed_file.status == "proposed" and proposed_file.supersedes_id is None
    approved_file = await service.approve_file(actors["owner"], proposed_file.id)
    assert approved_file.status == "current"

    # A propose-only grant parks even a workspace write as a proposal.
    await service.grant_access(
        actors["owner"],
        workspace.id,
        subject_kind="agent",
        subject_agent_id=agent.id,
        level="propose",
    )
    parked = await service.write_record(
        actors["agent"],
        workspace.id,
        type_name="status",
        fields={"subject": "w", "state": "draft"},
    )
    assert parked.status == "proposed"
