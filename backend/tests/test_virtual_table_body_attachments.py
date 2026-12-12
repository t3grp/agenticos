"""Record page attachments: validated types, record authority, range reads."""

import io
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.api.routes.v1 import _workspace_bytes
from app.api.routes.v1.virtual_tables import read_record_body_attachment
from app.core.exceptions import AuthorizationError, BadRequestError, NotFoundError
from app.core.permissions import AuthContext
from app.services.file_storage import LocalFileStorage
from app.services.virtual_tables import body as body_module
from app.services.virtual_tables.attachments import (
    MAX_ATTACHMENT_BYTES,
    attachment_prefix,
    validate_attachment,
)
from app.services.virtual_tables.body import BodyOperations
from app.services.virtual_tables.exceptions import TableArchivedError

pytestmark = pytest.mark.anyio

MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
PDF = b"%PDF-1.7\n" + b"\x00" * 64


@pytest.mark.parametrize(
    ("filename", "header", "mime", "kind"),
    [
        ("clip.mp4", MP4, "video/mp4", "video"),
        ("clip.webm", b"\x1a\x45\xdf\xa3" + b"\x00" * 32, "video/webm", "video"),
        ("song.mp3", b"ID3\x04\x00" + b"\x00" * 32, "audio/mpeg", "audio"),
        ("doc.pdf", PDF, "application/pdf", "file"),
        ("notes.md", b"# hello\n", "text/markdown", "file"),
        ("book.xlsx", b"PK\x03\x04" + b"\x00" * 32, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "file"),
    ],
)
def test_validate_attachment_accepts_magic_matched_types(filename, header, mime, kind):
    validated = validate_attachment(filename, len(header), header)
    assert (validated.mime_type, validated.kind, validated.filename) == (mime, kind, filename)


@pytest.mark.parametrize(
    ("filename", "header"),
    [
        ("page.html", b"<script>alert(1)</script>"),
        ("icon.svg", b"<svg onload=alert(1)>"),
        ("clip.mp4", b"<html>not a video</html>"),
        ("doc.pdf", b"PK\x03\x04 not a pdf"),
        ("no-extension", MP4),
        ("empty.mp4", b""),
    ],
)
def test_validate_attachment_refuses_script_and_spoofed_types(filename, header):
    with pytest.raises(BadRequestError):
        validate_attachment(filename, max(len(header), 1), header)


def test_validate_attachment_refuses_oversize_and_normalizes_name():
    with pytest.raises(BadRequestError):
        validate_attachment("clip.mp4", MAX_ATTACHMENT_BYTES + 1, MP4)
    validated = validate_attachment("../../my clip!.MP4", len(MP4), MP4)
    assert validated.filename == "my clip-.mp4"


def test_attachment_prefix_scopes_cleanup():
    org, table, record = uuid4(), uuid4(), uuid4()
    assert attachment_prefix(org) == f"table-attachments/{org}"
    assert attachment_prefix(org, table) == f"table-attachments/{org}/{table}"
    assert attachment_prefix(org, table, record) == f"table-attachments/{org}/{table}/{record}"


class _Db:
    @asynccontextmanager
    async def begin_nested(self):
        yield


@pytest.fixture
def setup(monkeypatch):
    org, user = uuid4(), uuid4()
    table = SimpleNamespace(id=uuid4(), organization_id=org, archived_at=None, row_policy=None)
    record = SimpleNamespace(id=uuid4(), values={}, body_markdown="", body_revision=0)
    ctx = AuthContext(user_id=user, organization_id=org, role="member")
    service = BodyOperations(_Db())  # type: ignore[arg-type]
    monkeypatch.setattr(service, "_load_table", AsyncMock(return_value=table))
    monkeypatch.setattr(service, "_columns", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        body_module.virtual_table_repo,
        "get_record_with_body",
        AsyncMock(return_value=record),
    )
    monkeypatch.setattr(body_module.quotas, "lock_storage", AsyncMock())
    monkeypatch.setattr(body_module.quotas, "enforce_storage", AsyncMock())
    monkeypatch.setattr(body_module, "may_view_row", AsyncMock(return_value=True))
    monkeypatch.setattr(body_module, "can_write_record", AsyncMock(return_value=True))
    return service, ctx, table, record


async def test_attachment_upload_admits_quota_before_bytes(setup, monkeypatch):
    service, ctx, table, record = setup
    order: list[str] = []
    created = SimpleNamespace(id=uuid4(), filename="clip.mp4")

    async def create(db, **kwargs):
        order.append("row")
        created.id = kwargs["attachment_id"]
        assert kwargs["storage_path"].startswith(
            f"table-attachments/{ctx.organization_id}/{table.id}/{record.id}/"
        )
        return created

    async def enforce(db, ctx_, table_id):
        order.append("quota")

    class _Storage:
        async def save_stream_at(self, path, source):
            order.append("bytes")
            assert source.read() == MP4

    monkeypatch.setattr(body_module.virtual_table_repo, "create_body_attachment", create)
    monkeypatch.setattr(body_module.quotas, "enforce_storage", enforce)
    monkeypatch.setattr(body_module, "get_file_storage", lambda: _Storage())
    attachment, validated = await service.upload_body_attachment(
        ctx, table.id, record.id, filename="clip.mp4", source=io.BytesIO(MP4)
    )
    assert attachment is created
    assert validated.kind == "video"
    assert order == ["row", "quota", "bytes"]


async def test_attachment_upload_refused_for_reader_and_archived(setup, monkeypatch):
    service, ctx, table, record = setup
    create = AsyncMock()
    monkeypatch.setattr(body_module.virtual_table_repo, "create_body_attachment", create)
    monkeypatch.setattr(body_module, "can_write_record", AsyncMock(return_value=False))
    with pytest.raises(AuthorizationError):
        await service.upload_body_attachment(
            ctx, table.id, record.id, filename="clip.mp4", source=io.BytesIO(MP4)
        )
    monkeypatch.setattr(body_module, "can_write_record", AsyncMock(return_value=True))
    table.archived_at = object()
    with pytest.raises(TableArchivedError):
        await service.upload_body_attachment(
            ctx, table.id, record.id, filename="clip.mp4", source=io.BytesIO(MP4)
        )
    create.assert_not_awaited()


async def test_attachment_read_hidden_record_is_not_found(setup, monkeypatch):
    service, ctx, table, record = setup
    monkeypatch.setattr(body_module, "may_view_row", AsyncMock(return_value=False))
    get = AsyncMock()
    monkeypatch.setattr(body_module.virtual_table_repo, "get_body_attachment", get)
    with pytest.raises(NotFoundError):
        await service.read_body_attachment(ctx, table.id, record.id, uuid4())
    get.assert_not_awaited()


async def test_attachment_discard_queues_object_cleanup_only_when_unused(setup, monkeypatch):
    service, ctx, table, record = setup
    queued = AsyncMock()
    monkeypatch.setattr(
        "app.worker.tasks.teardown_tasks.queue_external_state_cleanup", queued
    )
    delete = AsyncMock(return_value="table-attachments/x/clip.mp4")
    monkeypatch.setattr(
        body_module.virtual_table_repo, "delete_unused_body_attachment", delete
    )
    await service.discard_body_attachment(ctx, table.id, record.id, uuid4())
    assert queued.await_args.kwargs["required_paths"] == ["table-attachments/x/clip.mp4"]

    queued.reset_mock()
    delete.return_value = None  # referenced: retained, nothing queued
    await service.discard_body_attachment(ctx, table.id, record.id, uuid4())
    queued.assert_not_awaited()


async def test_attachment_route_answers_range_and_never_caches(tmp_path, monkeypatch):
    storage = LocalFileStorage(tmp_path)
    path = await storage.save("user", "clip.mp4", MP4)
    monkeypatch.setattr(_workspace_bytes, "get_file_storage", lambda: storage)
    attachment = SimpleNamespace(
        id=uuid4(), filename="clip.mp4", size=len(MP4), storage_path=path
    )
    service = SimpleNamespace(read_body_attachment=AsyncMock(return_value=attachment))
    ctx = AuthContext(user_id=uuid4(), organization_id=uuid4(), role="member")
    response = await read_record_body_attachment(
        uuid4(),
        uuid4(),
        attachment.id,
        "clip.mp4",
        ctx,
        service,  # type: ignore[arg-type]
        download=False,
        range_header="bytes=4-11",
    )
    assert response.status_code == 206
    assert response.headers["content-range"] == f"bytes 4-11/{len(MP4)}"
    assert response.headers["cache-control"] == "private, no-store"
    body = b"".join([chunk async for chunk in response.body_iterator])
    assert body == MP4[4:12]
