"""Republishing a page to rebind its data, against a real database (#581).

A table whose columns were archived and recreated under the same labels - what a
marketplace update does to a package table - leaves a page's bindings naming the
archived columns, so every load serves `source_changed`. The republish route
rebuilds each binding from its table id and its columns' labels and publishes the
same body again: the fields, filters (a select's operand by option label) and
sort resolve to the live columns, the actions are kept, and consent follows a
publish by the caller.
"""

import uuid
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthorizationError, NotFoundError
from app.core.permissions import AuthContext
from app.db.models.agent import Agent
from app.db.models.artifact import ArtifactMediaType
from app.db.models.organization import OrganizationMember
from app.db.models.resource_grant import GrantLevel
from app.repositories import artifact_repo, resource_grant_repo
from app.schemas.artifact import BindingFilter, BindingRequest, BindingSort
from app.schemas.virtual_table import ColumnInput, OptionInput, SchemaUpdate, TableRead
from app.services import artifact as artifacts
from app.services.artifact import ArtifactService
from app.services.file_storage import LocalFileStorage
from app.services.virtual_tables import VirtualTableService
from tests.integration.virtual_table_support import (
    cid,
    ctx_for,
    insert_rows,
    make_org,
    make_user,
    orders_table,
)

pytestmark = pytest.mark.anyio

READ = frozenset({"read"})
BODY = b"<p>orders</p>"


@pytest.fixture(autouse=True)
def storage(tmp_path: Path) -> Iterator[LocalFileStorage]:
    local = LocalFileStorage(tmp_path)
    with (
        patch("app.services.artifact.get_file_storage", return_value=local),
        patch("app.services.file_storage.get_file_storage", return_value=local),
    ):
        yield local


class _World:
    db: AsyncSession
    owner: AuthContext
    tables: VirtualTableService
    table: TableRead
    artifact_id: uuid.UUID
    actions: list[dict[str, str]]


async def _world(db: AsyncSession) -> _World:
    world = _World()
    world.db = db
    owner_user = await make_user(db)
    org = await make_org(db, owner=owner_user)
    world.owner = ctx_for(owner_user, org)
    world.tables = VirtualTableService(db)
    world.table = await orders_table(world.tables, world.owner)
    await insert_rows(
        db,
        world.table,
        [
            {
                cid(world.table, "Customer"): "Ann",
                cid(world.table, "Quantity"): 3,
                cid(world.table, "Status"): _option(world.table, "Status", "Open"),
            },
            {
                cid(world.table, "Customer"): "Bob",
                cid(world.table, "Quantity"): 1,
                cid(world.table, "Status"): _option(world.table, "Status", "Shipped"),
            },
        ],
    )
    agent = Agent(
        organization_id=org.id,
        name="Package agent",
        created_by_user_id=owner_user.id,
        slug=f"a-{uuid.uuid4().hex[:8]}",
    )
    db.add(agent)
    await db.flush()
    published = await artifacts.publish_with(
        db,
        organization_id=org.id,
        agent_id=agent.id,
        owner_user_id=owner_user.id,
        run_id=None,
        name="installed-orders",
        title="Installed orders",
        media_type=ArtifactMediaType.HTML,
        data=BODY,
        bindings={
            "orders": BindingRequest(
                table=world.table.id,
                fields={"customer": "Customer", "qty": "Quantity", "status": "Status"},
                filters=[BindingFilter(column="Status", op="eq", value="Open")],
                sort=BindingSort(by="Quantity", direction="desc"),
                limit=50,
            )
        },
        run_person=owner_user.id,
        table_grants={world.table.id: READ},
    )
    world.artifact_id = published.artifact_id
    version = await artifact_repo.latest_version(db, world.artifact_id)
    assert version is not None
    world.actions = [{"workflow_id": str(uuid.uuid4()), "label": "Approve"}]
    await artifact_repo.update_version(db, version=version, update_data={"actions": world.actions})
    return world


def _option(table: TableRead, label: str, choice: str) -> str:
    column = next(item for item in table.columns if item.label == label)
    return str(next(option.id for option in column.options if option.label == choice))


def _column(table: TableRead, label: str, *, archived: bool = False) -> uuid.UUID:
    return next(
        item.id for item in table.columns if item.label == label and item.archived is archived
    )


async def _recreate_columns(world: _World) -> TableRead:
    """Archive Quantity and Status and recreate both under the same labels."""
    current = await world.tables.describe_table(world.owner, world.table.id)
    kept = [
        ColumnInput(
            id=column.id,
            label=column.label,
            type=column.type,
            options=[OptionInput(id=option.id, label=option.label) for option in column.options],
        )
        for column in current.columns
        if not column.archived and column.label not in ("Quantity", "Status")
    ]
    recreated = await world.tables.update_schema(
        world.owner,
        current.id,
        SchemaUpdate(
            expected_version=current.schema_version,
            columns=[
                *kept,
                ColumnInput(label="Quantity", type="integer"),
                ColumnInput(
                    label="Status",
                    type="single_select",
                    options=[OptionInput(label="Open"), OptionInput(label="Shipped")],
                ),
            ],
        ),
    )
    world.table = recreated
    await insert_rows(
        world.db,
        recreated,
        [
            {
                cid(recreated, "Customer"): "Cid",
                cid(recreated, "Quantity"): 7,
                cid(recreated, "Status"): _option(recreated, "Status", "Open"),
            }
        ],
    )
    return recreated


async def _member(world: _World, *, page: GrantLevel | None) -> AuthContext:
    user = await make_user(world.db)
    world.db.add(
        OrganizationMember(
            organization_id=world.owner.organization_id, user_id=user.id, role="member"
        )
    )
    await world.db.flush()
    if page is not None:
        await resource_grant_repo.upsert(
            world.db,
            organization_id=world.owner.organization_id,
            subject_user_id=user.id,
            resource_type="artifact",
            resource_id=world.artifact_id,
            level=page,
        )
    return AuthContext(user_id=user.id, organization_id=world.owner.organization_id, role="member")


@pytest.mark.security
class TestRepublishRebinds:
    async def test_changed_sources_bind_to_the_live_columns_again(self, db: AsyncSession) -> None:
        world = await _world(db)
        table = await _recreate_columns(world)
        service = ArtifactService(db)
        before = await artifact_repo.latest_version(db, world.artifact_id)
        assert before is not None
        stale = await service.data(world.owner, world.artifact_id, before.id)
        assert stale.bindings["orders"].reason == "source_changed"

        detail = await service.republish(world.owner, world.artifact_id)

        assert detail.current_version is not None
        assert detail.current_version.number == 2
        latest = await artifact_repo.latest_version(db, world.artifact_id)
        assert latest is not None
        assert latest.sha256 == before.sha256
        assert latest.actions == world.actions
        [binding] = latest.bindings
        assert binding["table_id"] == str(table.id)
        assert binding["fields"]["qty"] == str(_column(table, "Quantity"))
        assert binding["fields"]["status"] == str(_column(table, "Status"))
        assert binding["fields"]["customer"] == str(_column(table, "Customer"))
        [condition] = binding["filters"]
        assert condition["column_id"] == str(_column(table, "Status"))
        assert condition["value"] == _option(table, "Status", "Open")
        assert binding["sort"] == {"by": str(_column(table, "Quantity")), "direction": "desc"}
        assert binding["limit"] == 50
        # Consent follows publish_with with the caller as run person: the query
        # changed and the owner has no auto-consent, so it waits for them.
        assert detail.consent is not None
        assert detail.consent.state == "pending"

    async def test_an_unchanged_republish_writes_no_version(self, db: AsyncSession) -> None:
        world = await _world(db)
        detail = await ArtifactService(db).republish(world.owner, world.artifact_id)
        assert detail.current_version is not None
        assert detail.current_version.number == 1

    async def test_the_owner_s_auto_consent_consents_the_rebind(self, db: AsyncSession) -> None:
        world = await _world(db)
        await _recreate_columns(world)
        row = await artifact_repo.get(
            db, world.artifact_id, organization_id=world.owner.organization_id
        )
        assert row is not None
        await artifact_repo.update(db, artifact=row, update_data={"auto_consent": True})
        detail = await ArtifactService(db).republish(world.owner, world.artifact_id)
        assert detail.consent is not None
        assert detail.consent.state == "consented"

    async def test_a_viewer_cannot_republish(self, db: AsyncSession) -> None:
        world = await _world(db)
        viewer = await _member(world, page=GrantLevel.READ)
        with pytest.raises(NotFoundError):
            await ArtifactService(db).republish(viewer, world.artifact_id)

    async def test_an_editor_who_cannot_read_the_table_is_refused(self, db: AsyncSession) -> None:
        world = await _world(db)
        editor = await _member(world, page=GrantLevel.EDIT)
        with pytest.raises(AuthorizationError, match="can't read"):
            await ArtifactService(db).republish(editor, world.artifact_id)
        latest = await artifact_repo.latest_version(db, world.artifact_id)
        assert latest is not None
        assert latest.number == 1
