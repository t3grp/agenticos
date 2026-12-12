"""A record's page body: its own revision, the record's authority, nothing else."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.exceptions import AuthorizationError, NotFoundError
from app.core.permissions import AuthContext
from app.schemas.virtual_table import MAX_BODY_MARKDOWN, RecordBodyRestore, RecordBodyUpdate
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
    snapshot = AsyncMock()
    monkeypatch.setattr(body_module.virtual_table_repo, "snapshot_record_body", snapshot)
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


async def test_body_image_upload_uses_record_authority_and_quota(setup, monkeypatch):
    service, ctx, table, record, _update = setup
    media = SimpleNamespace(id=uuid4())
    create = AsyncMock(return_value=media)
    monkeypatch.setattr(body_module.virtual_table_repo, "create_media", create)
    uploaded = await service.upload_body_image(
        ctx, table.id, record.id, b"\x89PNG\r\n\x1a\nexample"
    )
    assert uploaded is media
    assert create.await_args.kwargs["mime_type"] == "image/png"
    body_module.quotas.enforce_storage.assert_awaited()


async def test_body_image_upload_refused_for_reader(setup, monkeypatch):
    service, ctx, table, record, _update = setup
    monkeypatch.setattr(body_module, "can_write_record", AsyncMock(return_value=False))
    create = AsyncMock()
    monkeypatch.setattr(body_module.virtual_table_repo, "create_media", create)
    with pytest.raises(AuthorizationError):
        await service.upload_body_image(ctx, table.id, record.id, b"\x89PNG\r\n\x1a\nexample")
    create.assert_not_awaited()


async def test_body_image_discard_keeps_referenced_images(setup, monkeypatch):
    service, ctx, table, record, _update = setup
    discard = AsyncMock()
    monkeypatch.setattr(body_module.virtual_table_repo, "delete_unused_media", discard)
    media_id = uuid4()
    await service.discard_body_image(ctx, table.id, record.id, media_id)
    discard.assert_awaited_once()
    assert discard.await_args.kwargs["media_id"] == media_id


async def test_body_write_snapshots_the_prior_body(setup):
    service, ctx, table, record, _update = setup
    await service.update_record_body(
        ctx, table.id, record.id, RecordBodyUpdate(body_markdown="new", expected_revision=2)
    )
    body_module.virtual_table_repo.snapshot_record_body.assert_awaited_once()
    kwargs = body_module.virtual_table_repo.snapshot_record_body.await_args.kwargs
    assert kwargs["actor_user_id"] == ctx.user_id


async def test_history_list_and_preview_follow_record_visibility(setup, monkeypatch):
    from datetime import UTC, datetime

    service, ctx, table, record, _update = setup
    entry = SimpleNamespace(
        body_revision=1,
        body_markdown="older",
        actor_user_id=ctx.user_id,
        created_at=datetime.now(UTC),
    )
    monkeypatch.setattr(
        body_module.virtual_table_repo,
        "list_record_body_history",
        AsyncMock(return_value=[entry]),
    )
    monkeypatch.setattr(
        body_module.virtual_table_repo,
        "get_record_body_history_entry",
        AsyncMock(return_value=entry),
    )
    listed = await service.list_record_body_history(ctx, table.id, record.id)
    assert [e.body_revision for e in listed.entries] == [1]
    preview = await service.get_record_body_history_entry(ctx, table.id, record.id, 1)
    assert (preview.body_markdown, preview.body_revision) == ("older", 1)
    monkeypatch.setattr(body_module, "may_view_row", AsyncMock(return_value=False))
    with pytest.raises(NotFoundError):
        await service.list_record_body_history(ctx, table.id, record.id)


async def test_restore_writes_a_new_revision_and_keeps_current(setup, monkeypatch):
    service, ctx, table, record, update = setup
    entry = SimpleNamespace(body_revision=1, body_markdown="older")
    monkeypatch.setattr(
        body_module.virtual_table_repo,
        "get_record_body_history_entry",
        AsyncMock(return_value=entry),
    )
    read = await service.restore_record_body(
        ctx, table.id, record.id, 1, RecordBodyRestore(expected_revision=2)
    )
    assert (read.body_markdown, read.body_revision) == ("older", 3)
    body_module.virtual_table_repo.snapshot_record_body.assert_awaited_once()
    update.assert_awaited_once()


async def test_restore_missing_revision_is_not_found(setup, monkeypatch):
    service, ctx, table, record, update = setup
    monkeypatch.setattr(
        body_module.virtual_table_repo,
        "get_record_body_history_entry",
        AsyncMock(return_value=None),
    )
    with pytest.raises(NotFoundError):
        await service.restore_record_body(
            ctx, table.id, record.id, 9, RecordBodyRestore(expected_revision=2)
        )
    update.assert_not_awaited()
