"""A record's page body: its own revision, the record's authority, nothing else."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.exceptions import AuthorizationError, NotFoundError
from app.core.permissions import AuthContext
from app.schemas.virtual_table import MAX_BODY_MARKDOWN, RecordBodyUpdate
from app.services.virtual_tables import body as body_module
from app.services.virtual_tables.body import BodyOperations
from app.services.virtual_tables.exceptions import RevisionConflictError, TableArchivedError

pytestmark = pytest.mark.anyio


class _Db:
    @asynccontextmanager
    async def begin_nested(self):
        yield


@pytest.fixture
def setup(monkeypatch):
    org, user = uuid4(), uuid4()
    table = SimpleNamespace(id=uuid4(), organization_id=org, archived_at=None, row_policy=None)
    record = SimpleNamespace(
        id=uuid4(), values={}, body_markdown="old", body_revision=2, revision=7
    )
    ctx = AuthContext(user_id=user, organization_id=org, role="member")
    service = BodyOperations(_Db())  # type: ignore[arg-type]
    monkeypatch.setattr(service, "_load_table", AsyncMock(return_value=table))
    monkeypatch.setattr(service, "_columns", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        body_module.virtual_table_repo,
        "get_record_with_body",
        AsyncMock(return_value=record),
    )
    update = AsyncMock(
        side_effect=lambda db, rec, *, body_markdown, body_revision: (
            setattr(rec, "body_markdown", body_markdown),
            setattr(rec, "body_revision", body_revision),
        )
    )
    monkeypatch.setattr(body_module.virtual_table_repo, "update_record_body", update)
    monkeypatch.setattr(body_module.quotas, "lock_storage", AsyncMock())
    monkeypatch.setattr(body_module.quotas, "enforce_storage", AsyncMock())
    monkeypatch.setattr(body_module, "may_view_row", AsyncMock(return_value=True))
    monkeypatch.setattr(body_module, "can_write_record", AsyncMock(return_value=True))
    return service, ctx, table, record, update


async def test_body_write_moves_only_the_body_revision(setup):
    service, ctx, table, record, update = setup
    read = await service.update_record_body(
        ctx, table.id, record.id, RecordBodyUpdate(body_markdown="new", expected_revision=2)
    )
    assert (read.body_markdown, read.body_revision, read.access) == ("new", 3, "write")
    assert record.revision == 7
    update.assert_awaited_once()


async def test_stale_body_revision_is_refused_and_writes_nothing(setup):
    service, ctx, table, record, update = setup
    with pytest.raises(RevisionConflictError):
        await service.update_record_body(
            ctx, table.id, record.id, RecordBodyUpdate(body_markdown="new", expected_revision=1)
        )
    update.assert_not_awaited()


async def test_unchanged_body_keeps_its_revision(setup):
    service, ctx, table, record, update = setup
    read = await service.update_record_body(
        ctx, table.id, record.id, RecordBodyUpdate(body_markdown="old", expected_revision=2)
    )
    assert read.body_revision == 2
    update.assert_not_awaited()


async def test_reader_who_cannot_write_is_refused(setup, monkeypatch):
    service, ctx, table, record, _update = setup
    monkeypatch.setattr(body_module, "can_write_record", AsyncMock(return_value=False))
    with pytest.raises(AuthorizationError):
        await service.update_record_body(
            ctx, table.id, record.id, RecordBodyUpdate(body_markdown="new", expected_revision=2)
        )


async def test_record_outside_visibility_is_not_found(setup, monkeypatch):
    service, ctx, table, record, _update = setup
    monkeypatch.setattr(body_module, "may_view_row", AsyncMock(return_value=False))
    with pytest.raises(NotFoundError):
        await service.get_record_body(ctx, table.id, record.id)


async def test_archived_table_body_is_read_only(setup):
    service, ctx, table, record, _update = setup
    table.archived_at = object()
    with pytest.raises(TableArchivedError):
        await service.update_record_body(
            ctx, table.id, record.id, RecordBodyUpdate(body_markdown="new", expected_revision=2)
        )


def test_body_length_ceiling_matches_rich_text():
    with pytest.raises(ValidationError):
        RecordBodyUpdate(body_markdown="x" * (MAX_BODY_MARKDOWN + 1), expected_revision=0)


async def test_a_body_is_read_with_the_caller_s_access_on_the_record(setup, monkeypatch):
    service, ctx, table, record, _update = setup

    read = await service.get_record_body(ctx, table.id, record.id)

    assert (read.record_id, read.body_markdown, read.body_revision, read.access) == (
        record.id,
        "old",
        2,
        "write",
    )
    monkeypatch.setattr(body_module, "can_write_record", AsyncMock(return_value=False))
    read = await service.get_record_body(ctx, table.id, record.id)
    assert read.access == "read"


@pytest.mark.security
async def test_writing_a_body_the_caller_cannot_see_is_not_found(setup, monkeypatch):
    service, ctx, table, record, update = setup
    monkeypatch.setattr(body_module, "can_write_record", AsyncMock(return_value=False))
    monkeypatch.setattr(body_module, "may_view_row", AsyncMock(return_value=False))

    with pytest.raises(NotFoundError, match="Record not found"):
        await service.update_record_body(
            ctx, table.id, record.id, RecordBodyUpdate(body_markdown="new", expected_revision=2)
        )
    update.assert_not_awaited()


async def test_a_missing_record_s_body_is_not_found(setup, monkeypatch):
    service, ctx, table, record, _update = setup
    monkeypatch.setattr(
        body_module.virtual_table_repo,
        "get_record_with_body",
        AsyncMock(return_value=None),
    )

    with pytest.raises(NotFoundError, match="Record not found"):
        await service.get_record_body(ctx, table.id, record.id)


# -- the repository statements stay inside their scope ------------------------


class _RepoDb:
    """A session stand-in recording statements instead of executing them."""

    def __init__(self, record=None):
        self.statements: list = []
        self.record = record

    async def execute(self, statement):
        self.statements.append(statement)
        record = self.record
        return SimpleNamespace(scalar_one_or_none=lambda: record)


@pytest.mark.security
async def test_the_body_read_is_scoped_to_its_table_and_organization():
    from app.repositories import virtual_table_repo

    org, table_id, record_id = uuid4(), uuid4(), uuid4()
    record = SimpleNamespace(id=record_id, body_markdown="page", body_revision=1)
    for for_update in (False, True):
        db = _RepoDb(record)
        found = await virtual_table_repo.get_record_with_body(
            db,  # type: ignore[arg-type]
            record_id,
            table_id=table_id,
            organization_id=org,
            for_update=for_update,
        )
        assert found is record
        sql = str(db.statements[0].compile(compile_kwargs={"literal_binds": True}))
        assert "virtual_table_records.id =" in sql
        assert "virtual_table_records.table_id =" in sql
        assert "virtual_table_records.organization_id =" in sql
        assert ("FOR UPDATE" in sql) is for_update


async def test_the_body_write_touches_only_the_body_columns():
    from app.repositories import virtual_table_repo

    record = SimpleNamespace(
        id=uuid4(), values={"name": "Ada"}, revision=7, body_markdown="old", body_revision=2
    )
    db = _RepoDb()

    await virtual_table_repo.update_record_body(
        db,  # type: ignore[arg-type]
        record,  # type: ignore[arg-type]
        body_markdown="new",
        body_revision=3,
    )

    sql = str(db.statements[0].compile(compile_kwargs={"literal_binds": True}))
    assert sql.startswith("UPDATE virtual_table_records SET body_markdown=")
    assert "body_revision=" in sql
    assert "values=" not in sql and "revision=" not in sql.replace("body_revision=", "")
    assert (record.body_markdown, record.body_revision, record.revision) == ("new", 3, 7)
