"""Unbound table media requires authority over all rows, before loading bytes."""

from dataclasses import dataclass, replace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.core.permissions import AuthContext
from app.db.models.resource_grant import GrantLevel
from app.db.models.virtual_table import VirtualTable, VirtualTableMedia
from app.schemas.virtual_table import ColumnDef, RowPolicy
from app.services.access import TABLE
from app.services.authz import PrincipalService
from app.services.virtual_tables import media as media_module
from app.services.virtual_tables.exceptions import InvalidRowPolicyError
from app.services.virtual_tables.media import MediaOperations

pytestmark = pytest.mark.anyio


@dataclass
class MediaReadSetup:
    service: MediaOperations
    ctx: AuthContext
    table: VirtualTable
    image: VirtualTableMedia
    column: ColumnDef
    found: AsyncMock
    columns: AsyncMock


@pytest.fixture
def media_read(monkeypatch: pytest.MonkeyPatch) -> MediaReadSetup:
    ctx = AuthContext(user_id=uuid4(), organization_id=uuid4(), role="viewer")
    column = ColumnDef(id=uuid4(), label="Assignee", type="user")
    table = VirtualTable(
        id=uuid4(),
        organization_id=ctx.organization_id,
        owner_user_id=uuid4(),
        row_policy=None,
        archived_at=None,
    )
    image = VirtualTableMedia(
        id=uuid4(),
        organization_id=ctx.organization_id,
        table_id=table.id,
        mime_type="image/png",
        data=b"image bytes",
    )
    service = MediaOperations(MagicMock(spec=AsyncSession))
    found = AsyncMock(return_value=image)
    columns = AsyncMock(return_value=[column])
    monkeypatch.setattr(service, "_load_table", AsyncMock(return_value=table))
    monkeypatch.setattr(service, "_columns", columns)
    monkeypatch.setattr(media_module.virtual_table_repo, "get_media", found)
    return MediaReadSetup(service, ctx, table, image, column, found, columns)


def _restrict_rows(media_read: MediaReadSetup, rule: str) -> None:
    media_read.table.row_policy = (
        RowPolicy(rule="grants")
        if rule == "grants"
        else RowPolicy(
            rule="assignee",
            view_column_id=media_read.column.id,
            edit_column_id=media_read.column.id,
        )
    ).model_dump(mode="json")


@pytest.mark.security
@pytest.mark.parametrize("rule", ["assignee", "grants"])
@pytest.mark.parametrize("role", ["viewer", "member", "builder", "operator"])
async def test_row_restricted_readers_never_load_unbound_image_bytes(
    media_read: MediaReadSetup, rule: str, role: str
) -> None:
    _restrict_rows(media_read, rule)
    media_read.ctx = replace(media_read.ctx, role=role)

    with pytest.raises(NotFoundError, match="Table image not found"):
        await media_read.service.read_image(
            media_read.ctx, media_read.table.id, media_read.image.id
        )

    media_read.found.assert_not_awaited()


@pytest.mark.parametrize("rule", ["assignee", "grants"])
@pytest.mark.parametrize("authority", ["owner", "admin", "table-owner", "app-admin"])
async def test_valid_whole_table_authority_preserves_image_reads(
    media_read: MediaReadSetup, rule: str, authority: str
) -> None:
    _restrict_rows(media_read, rule)
    if authority == "table-owner":
        media_read.table.owner_user_id = media_read.ctx.user_id
    elif authority == "app-admin":
        media_read.ctx = replace(media_read.ctx, is_app_admin=True)
    else:
        media_read.ctx = replace(media_read.ctx, role=authority)

    assert (
        await media_read.service.read_image(
            media_read.ctx, media_read.table.id, media_read.image.id
        )
        is media_read.image
    )
    media_read.found.assert_awaited_once()


@pytest.mark.parametrize("policy", [None, {"rule": "none"}])
async def test_unrestricted_rows_preserve_unreferenced_and_historical_images(
    media_read: MediaReadSetup, policy: dict[str, str] | None
) -> None:
    media_read.table.row_policy = policy

    assert (
        await media_read.service.read_image(
            media_read.ctx, media_read.table.id, media_read.image.id
        )
        is media_read.image
    )
    media_read.columns.assert_not_awaited()


@pytest.mark.security
async def test_invalid_policy_cannot_expose_images_to_an_administrator(
    media_read: MediaReadSetup,
) -> None:
    media_read.ctx = replace(media_read.ctx, role="admin")
    media_read.table.row_policy = {"rule": "unknown"}

    with pytest.raises(InvalidRowPolicyError):
        await media_read.service.read_image(
            media_read.ctx, media_read.table.id, media_read.image.id
        )

    media_read.found.assert_not_awaited()


@pytest.mark.security
async def test_missing_policy_column_cannot_expose_images_to_an_administrator(
    media_read: MediaReadSetup,
) -> None:
    media_read.ctx = replace(media_read.ctx, role="admin")
    _restrict_rows(media_read, "assignee")
    media_read.columns.return_value = []

    with pytest.raises(NotFoundError, match="Table image not found"):
        await media_read.service.read_image(
            media_read.ctx, media_read.table.id, media_read.image.id
        )

    media_read.found.assert_not_awaited()


@pytest.mark.security
async def test_table_granted_agent_still_cannot_read_row_restricted_media(
    media_read: MediaReadSetup,
) -> None:
    _restrict_rows(media_read, "grants")
    media_read.ctx = PrincipalService(MagicMock()).for_agent_identity(
        organization_id=media_read.ctx.organization_id,
        agent_id=uuid4(),
        grants=[(TABLE, media_read.table.id, GrantLevel.READ)],
    )

    with pytest.raises(NotFoundError, match="Table image not found"):
        await media_read.service.read_image(
            media_read.ctx, media_read.table.id, media_read.image.id
        )

    media_read.found.assert_not_awaited()


@pytest.mark.security
async def test_new_row_restrictions_take_effect_on_the_next_image_read(
    media_read: MediaReadSetup,
) -> None:
    await media_read.service.read_image(media_read.ctx, media_read.table.id, media_read.image.id)
    media_read.found.reset_mock()
    _restrict_rows(media_read, "assignee")

    with pytest.raises(NotFoundError, match="Table image not found"):
        await media_read.service.read_image(
            media_read.ctx, media_read.table.id, media_read.image.id
        )

    media_read.found.assert_not_awaited()
