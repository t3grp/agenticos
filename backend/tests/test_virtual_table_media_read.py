"""A table image named by a hidden record does not leak past its row policy."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.core.exceptions import NotFoundError
from app.core.permissions import AuthContext
from app.services.virtual_tables import media as media_module
from app.services.virtual_tables.media import MediaOperations

pytestmark = pytest.mark.anyio


@pytest.fixture
def setup(monkeypatch):
    org, user = uuid4(), uuid4()
    table = SimpleNamespace(
        id=uuid4(),
        organization_id=org,
        archived_at=None,
        row_policy={
            "rule": "assignee",
            "view_column_id": str(uuid4()),
            "edit_column_id": str(uuid4()),
        },
    )
    media = SimpleNamespace(id=uuid4(), data=b"png", mime_type="image/png")
    ctx = AuthContext(user_id=user, organization_id=org, role="member")
    service = MediaOperations(object())  # type: ignore[arg-type]
    monkeypatch.setattr(service, "_load_table", AsyncMock(return_value=table))
    monkeypatch.setattr(service, "_columns", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        media_module.virtual_table_repo, "get_media", AsyncMock(return_value=media)
    )
    monkeypatch.setattr(
        media_module.virtual_table_repo,
        "media_referencing_records",
        AsyncMock(return_value=[(uuid4(), {})]),
    )
    return service, ctx, table, media


async def test_image_of_hidden_record_is_not_found(setup, monkeypatch):
    service, ctx, table, media = setup
    monkeypatch.setattr(media_module, "may_view_row", AsyncMock(return_value=False))
    with pytest.raises(NotFoundError):
        await service.read_image(ctx, table.id, media.id)


async def test_image_of_visible_record_reads(setup, monkeypatch):
    service, ctx, table, media = setup
    monkeypatch.setattr(media_module, "may_view_row", AsyncMock(return_value=True))
    assert await service.read_image(ctx, table.id, media.id) is media


async def test_unreferenced_image_keeps_table_view_rule(setup, monkeypatch):
    service, ctx, table, media = setup
    monkeypatch.setattr(
        media_module.virtual_table_repo,
        "media_referencing_records",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(media_module, "may_view_row", AsyncMock(return_value=False))
    assert await service.read_image(ctx, table.id, media.id) is media
