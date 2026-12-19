"""Table trigger reads preserve workflow sharing and whole-table history authority."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from app.core.exceptions import AuthorizationError, NotFoundError
from app.core.permissions import AuthContext, Perm
from app.db.models.resource_grant import GrantLevel
from app.db.models.virtual_table import VirtualTable
from app.db.models.virtual_table_trigger import TableTriggerAdmission, VirtualTableTrigger
from app.db.models.workflow import Workflow, WorkflowVersion
from app.repositories import resource_grant_repo, virtual_table_repo
from app.repositories import task as task_repo
from app.repositories import virtual_table_trigger as trigger_repo
from app.repositories import workflow as workflow_repo
from app.schemas.virtual_table import ColumnDef, RowPolicy
from app.schemas.virtual_table_trigger import TableTriggerUpdate
from app.services.access import TABLE, WORKFLOW
from app.services.authz import PrincipalService
from app.services.virtual_tables import _base
from app.services.virtual_tables import triggers as trigger_module
from app.services.virtual_tables.exceptions import InvalidRowPolicyError
from app.services.virtual_tables.triggers import TableTriggerService

pytestmark = pytest.mark.anyio


@dataclass
class ReadSetup:
    service: TableTriggerService
    ctx: AuthContext
    table: VirtualTable
    workflow: Workflow
    trigger: VirtualTableTrigger
    column: ColumnDef
    grants: dict[UUID, GrantLevel]
    history: AsyncMock
    update: AsyncMock
    versions: AsyncMock


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> ReadSetup:
    ctx = AuthContext(user_id=uuid4(), organization_id=uuid4(), role="viewer")
    now = datetime.now(UTC)
    column = ColumnDef(id=uuid4(), label="Assignee", type="user")
    table = VirtualTable(
        id=uuid4(),
        organization_id=ctx.organization_id,
        owner_user_id=uuid4(),
        visibility="org",
        name="Shared table",
        schema_version=1,
        row_policy=None,
        archived_at=None,
    )
    workflow = Workflow(
        id=uuid4(),
        organization_id=ctx.organization_id,
        owner_user_id=uuid4(),
        visibility="private",
        name="Restricted workflow",
        status="active",
    )
    trigger = VirtualTableTrigger(
        id=uuid4(),
        organization_id=ctx.organization_id,
        table_id=table.id,
        workflow_id=workflow.id,
        workflow_version_id=uuid4(),
        node_instance_id=uuid4(),
        revision=1,
        filters=[],
        events=["created"],
        watched_column_ids=[],
        execution_principal_user_id=workflow.owner_user_id,
        is_active=True,
        activated_at=now,
        created_at=now,
        updated_at=now,
    )
    admission = TableTriggerAdmission(
        id=uuid4(),
        trigger_revision=1,
        status="queued",
        reason=None,
        workflow_run_id=uuid4(),
        created_at=now,
    )
    grants: dict[UUID, GrantLevel] = {}
    db = MagicMock(refresh=AsyncMock())
    history = AsyncMock(return_value=([admission], 7))
    update = AsyncMock(return_value=trigger)
    versions = AsyncMock(return_value=WorkflowVersion(version=3))
    monkeypatch.setattr(_base, "bind_table_access", AsyncMock())
    monkeypatch.setattr(task_repo, "for_table", AsyncMock(return_value=None))
    monkeypatch.setattr(virtual_table_repo, "get_table", AsyncMock(return_value=table))
    monkeypatch.setattr(
        virtual_table_repo,
        "get_schema_version",
        AsyncMock(return_value=SimpleNamespace(columns=[column.model_dump(mode="json")])),
    )
    monkeypatch.setattr(trigger_repo, "get", AsyncMock(return_value=trigger))
    monkeypatch.setattr(trigger_repo, "list_for_table", AsyncMock(return_value=[trigger]))
    monkeypatch.setattr(trigger_repo, "list_admissions", history)
    monkeypatch.setattr(trigger_repo, "update", update)
    monkeypatch.setattr(workflow_repo, "get", AsyncMock(return_value=workflow))
    monkeypatch.setattr(workflow_repo, "get_version", versions)
    monkeypatch.setattr(
        resource_grant_repo,
        "get_level",
        AsyncMock(side_effect=lambda _db, *, resource_id, **_: grants.get(resource_id)),
    )
    monkeypatch.setattr(trigger_module, "record_audit", AsyncMock())
    return ReadSetup(
        TableTriggerService(db),
        ctx,
        table,
        workflow,
        trigger,
        column,
        grants,
        history,
        update,
        versions,
    )


def _restrict_rows(reads: ReadSetup) -> None:
    reads.table.row_policy = RowPolicy(
        rule="assignee",
        view_column_id=reads.column.id,
        edit_column_id=reads.column.id,
    ).model_dump(mode="json")


@pytest.mark.security
@pytest.mark.parametrize("level", [None, GrantLevel.READ, GrantLevel.USE, GrantLevel.EDIT])
async def test_trigger_listing_honours_current_workflow_grants(
    reads: ReadSetup, level: GrantLevel | None
) -> None:
    if level is not None:
        reads.grants[reads.workflow.id] = level

    page = await reads.service.list_for_table(reads.ctx, reads.table.id)

    assert [item.id for item in page.items] == ([] if level is None else [reads.trigger.id])
    if level is None:
        reads.versions.assert_not_awaited()
        assert reads.workflow.name not in page.model_dump_json()
    else:
        assert page.items[0].workflow_name == reads.workflow.name
        assert page.items[0].version_number == 3


async def test_trigger_listing_retains_owned_and_organization_visible_workflows(
    reads: ReadSetup,
) -> None:
    reads.workflow.owner_user_id = reads.ctx.user_id
    owned = await reads.service.list_for_table(reads.ctx, reads.table.id)
    assert [item.id for item in owned.items] == [reads.trigger.id]

    reads.workflow.owner_user_id = uuid4()
    reads.workflow.visibility = "org"
    shared = await reads.service.list_for_table(reads.ctx, reads.table.id)
    assert [item.id for item in shared.items] == [reads.trigger.id]


@pytest.mark.security
async def test_revoked_workflow_grants_remove_trigger_metadata_and_history(
    reads: ReadSetup,
) -> None:
    reads.grants[reads.workflow.id] = GrantLevel.READ
    assert (await reads.service.list_for_table(reads.ctx, reads.table.id)).items
    reads.grants.clear()

    assert (await reads.service.list_for_table(reads.ctx, reads.table.id)).items == []
    with pytest.raises(NotFoundError, match="Trigger not found"):
        await reads.service.admissions(
            reads.ctx, reads.table.id, reads.trigger.id, skip=0, limit=10
        )
    reads.history.assert_not_awaited()


async def test_workflow_read_grant_allows_unrestricted_history_and_preserves_pagination(
    reads: ReadSetup,
) -> None:
    reads.grants[reads.workflow.id] = GrantLevel.READ

    page = await reads.service.admissions(
        reads.ctx, reads.table.id, reads.trigger.id, skip=5, limit=10
    )

    assert page.total == 7
    assert len(page.items) == 1
    assert page.items[0].status == "queued"
    reads.history.assert_awaited_once_with(
        reads.service.db, trigger_id=reads.trigger.id, skip=5, limit=10
    )


@pytest.mark.security
@pytest.mark.parametrize("role", ["viewer", "member", "builder", "operator"])
async def test_row_filtered_callers_cannot_read_whole_table_history(
    reads: ReadSetup, role: str
) -> None:
    reads.ctx = replace(reads.ctx, role=role)
    reads.grants[reads.workflow.id] = GrantLevel.READ
    _restrict_rows(reads)

    with pytest.raises(AuthorizationError, match="access to every row"):
        await reads.service.admissions(
            reads.ctx, reads.table.id, reads.trigger.id, skip=0, limit=10
        )

    reads.history.assert_not_awaited()


@pytest.mark.parametrize("authority", ["owner", "admin", "table-owner", "app-admin"])
async def test_existing_row_policy_bypass_preserves_history_for_authorized_readers(
    reads: ReadSetup, authority: str
) -> None:
    reads.grants[reads.workflow.id] = GrantLevel.READ
    _restrict_rows(reads)
    if authority == "table-owner":
        reads.table.owner_user_id = reads.ctx.user_id
    elif authority == "app-admin":
        reads.ctx = replace(reads.ctx, is_app_admin=True)
    else:
        reads.ctx = replace(reads.ctx, role=authority)

    page = await reads.service.admissions(
        reads.ctx, reads.table.id, reads.trigger.id, skip=0, limit=10
    )

    assert page.total == 7
    assert len(page.items) == 1


@pytest.mark.security
async def test_grant_filtered_rows_do_not_allow_whole_table_history(reads: ReadSetup) -> None:
    reads.grants[reads.workflow.id] = GrantLevel.READ
    reads.table.row_policy = RowPolicy(rule="grants").model_dump(mode="json")

    with pytest.raises(AuthorizationError, match="access to every row"):
        await reads.service.admissions(
            reads.ctx, reads.table.id, reads.trigger.id, skip=0, limit=10
        )

    reads.history.assert_not_awaited()


@pytest.mark.security
async def test_invalid_row_policy_refuses_history_even_for_an_administrator(
    reads: ReadSetup,
) -> None:
    reads.ctx = replace(reads.ctx, role="admin")
    reads.table.row_policy = {"rule": "unknown"}

    with pytest.raises(InvalidRowPolicyError):
        await reads.service.admissions(
            reads.ctx, reads.table.id, reads.trigger.id, skip=0, limit=10
        )

    reads.history.assert_not_awaited()


@pytest.mark.security
async def test_missing_policy_column_refuses_history_even_for_an_administrator(
    reads: ReadSetup,
) -> None:
    reads.ctx = replace(reads.ctx, role="admin")
    _restrict_rows(reads)
    reads.table.row_policy["view_column_id"] = str(uuid4())

    with pytest.raises(AuthorizationError, match="access to every row"):
        await reads.service.admissions(
            reads.ctx, reads.table.id, reads.trigger.id, skip=0, limit=10
        )

    reads.history.assert_not_awaited()


@pytest.mark.security
async def test_workflow_in_another_tenant_is_hidden_even_from_its_owner(reads: ReadSetup) -> None:
    reads.ctx = replace(reads.ctx, role="owner")
    reads.workflow.owner_user_id = reads.ctx.user_id
    reads.workflow.organization_id = uuid4()
    reads.grants[reads.workflow.id] = GrantLevel.EDIT

    assert (await reads.service.list_for_table(reads.ctx, reads.table.id)).items == []
    with pytest.raises(NotFoundError, match="Trigger not found"):
        await reads.service.admissions(
            reads.ctx, reads.table.id, reads.trigger.id, skip=0, limit=10
        )
    reads.history.assert_not_awaited()
    reads.versions.assert_not_awaited()


@pytest.mark.security
async def test_table_in_another_tenant_stays_unreachable_to_its_owner(reads: ReadSetup) -> None:
    reads.ctx = replace(reads.ctx, role="owner")
    reads.table.owner_user_id = reads.ctx.user_id
    reads.table.organization_id = uuid4()

    with pytest.raises(NotFoundError, match="Table not found"):
        await reads.service.list_for_table(reads.ctx, reads.table.id)
    with pytest.raises(NotFoundError, match="Table not found"):
        await reads.service.admissions(
            reads.ctx, reads.table.id, reads.trigger.id, skip=0, limit=10
        )
    reads.history.assert_not_awaited()
    reads.versions.assert_not_awaited()


@pytest.mark.security
async def test_missing_workflow_has_no_trigger_metadata_or_history(
    reads: ReadSetup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workflow_repo, "get", AsyncMock(return_value=None))

    assert (await reads.service.list_for_table(reads.ctx, reads.table.id)).items == []
    with pytest.raises(NotFoundError, match="Trigger not found"):
        await reads.service.admissions(
            reads.ctx, reads.table.id, reads.trigger.id, skip=0, limit=10
        )
    reads.history.assert_not_awaited()
    reads.versions.assert_not_awaited()


@pytest.mark.security
async def test_pause_cannot_return_a_workflow_the_table_editor_cannot_view(
    reads: ReadSetup,
) -> None:
    reads.ctx = replace(reads.ctx, role="member")
    reads.table.owner_user_id = reads.ctx.user_id

    with pytest.raises(NotFoundError, match="Trigger not found"):
        await reads.service.set_active(
            reads.ctx, reads.table.id, reads.trigger.id, TableTriggerUpdate(is_active=False)
        )

    reads.update.assert_not_awaited()
    reads.versions.assert_not_awaited()


async def test_table_editor_with_workflow_read_grant_can_still_pause(reads: ReadSetup) -> None:
    reads.ctx = replace(reads.ctx, role="member")
    reads.table.owner_user_id = reads.ctx.user_id
    reads.grants[reads.workflow.id] = GrantLevel.READ

    answer = await reads.service.set_active(
        reads.ctx, reads.table.id, reads.trigger.id, TableTriggerUpdate(is_active=False)
    )

    assert answer.workflow_name == reads.workflow.name
    reads.update.assert_awaited_once()
    assert reads.update.await_args.kwargs["update_data"] == {"is_active": False}


@pytest.mark.security
@pytest.mark.parametrize("workflow_granted", [False, True])
async def test_agent_principal_needs_a_workflow_grant_in_addition_to_its_table_grant(
    reads: ReadSetup, workflow_granted: bool
) -> None:
    grants = [(TABLE, reads.table.id, GrantLevel.READ)]
    if workflow_granted:
        grants.append((WORKFLOW, reads.workflow.id, GrantLevel.READ))
    reads.ctx = PrincipalService(MagicMock()).for_agent_identity(
        organization_id=reads.ctx.organization_id, agent_id=uuid4(), grants=grants
    )

    page = await reads.service.list_for_table(reads.ctx, reads.table.id)

    assert [item.id for item in page.items] == ([reads.trigger.id] if workflow_granted else [])
    if not workflow_granted:
        with pytest.raises(NotFoundError, match="Trigger not found"):
            await reads.service.admissions(
                reads.ctx, reads.table.id, reads.trigger.id, skip=0, limit=10
            )
        reads.history.assert_not_awaited()


@pytest.mark.security
async def test_workflow_grants_do_not_widen_a_keys_missing_view_scope(reads: ReadSetup) -> None:
    reads.table.owner_user_id = reads.ctx.user_id
    reads.grants[reads.workflow.id] = GrantLevel.EDIT
    reads.ctx = replace(
        reads.ctx,
        role="member",
        api_key_id=uuid4(),
        key_scopes=frozenset(
            {Perm.TABLES_VIEW, Perm.TABLES_EDIT, Perm.WORKFLOWS_EDIT, Perm.WORKFLOWS_RUN}
        ),
    )

    assert (await reads.service.list_for_table(reads.ctx, reads.table.id)).items == []
    with pytest.raises(NotFoundError, match="Trigger not found"):
        await reads.service.admissions(
            reads.ctx, reads.table.id, reads.trigger.id, skip=0, limit=10
        )
    with pytest.raises(NotFoundError, match="Trigger not found"):
        await reads.service.set_active(
            reads.ctx, reads.table.id, reads.trigger.id, TableTriggerUpdate(is_active=False)
        )

    reads.history.assert_not_awaited()
    reads.update.assert_not_awaited()
    reads.versions.assert_not_awaited()
