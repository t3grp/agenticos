"""Target routes: collections gated, per-target routes resolved by grants (#485)."""

import uuid
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import AsyncClient

from app.api import deps
from app.core.config import settings
from app.core.permissions import AuthContext, OrgRoleName
from app.main import app
from app.schemas.network_target import NetworkTargetList, NetworkTargetRead

pytestmark = pytest.mark.anyio

_ORG_ID = uuid.UUID("c7e9b8a4-48eb-4a5f-ae15-58b3b294cecb")
_USER_ID = uuid.UUID("ca71134c-7b79-4a49-a8e1-dfd65b7f7f2b")
_CONNECTION_ID = uuid.UUID("c48f5ac1-b465-40c9-b1ca-2f3e8f4876f5")
_TARGET_ID = uuid.UUID("d48f5ac1-b465-40c9-b1ca-2f3e8f4876f5")
_V1 = settings.API_V1_STR


def _read(**overrides: Any) -> NetworkTargetRead:
    now = datetime.now(UTC)
    values: dict[str, Any] = {
        "id": _TARGET_ID,
        "organization_id": _ORG_ID,
        "connection_id": _CONNECTION_ID,
        "owner_user_id": _USER_ID,
        "visibility": "private",
        "peer_id": "peer-1",
        "hostname": "nas",
        "dns_name": "nas.example.ts.net.",
        "service_type": "https",
        "port": 443,
        "path_prefix": None,
        "allowed_actions": ["probe", "request"],
        "label": "Intranet",
        "can_use": True,
        "can_manage": True,
        "created_at": now,
        "updated_at": now,
    }
    return NetworkTargetRead(**(values | overrides))


@pytest.fixture
def service() -> MagicMock:
    stub = MagicMock()
    stub.list_shared = AsyncMock(return_value=NetworkTargetList(items=[_read()], total=1))
    stub.list_by_connection = AsyncMock(return_value=NetworkTargetList(items=[_read()], total=1))
    stub.get = AsyncMock(return_value=_read())
    stub.create = AsyncMock(return_value=_read())
    stub.update = AsyncMock(return_value=_read(label="Renamed"))
    stub.delete = AsyncMock(return_value=None)
    return stub


def _as(client: AsyncClient, service: MagicMock, role: OrgRoleName) -> AsyncClient:
    caller = AuthContext(user_id=_USER_ID, organization_id=_ORG_ID, role=role)
    app.dependency_overrides[deps.get_auth_context] = lambda: caller
    app.dependency_overrides[deps.get_network_target_service] = lambda: service
    return client


async def test_member_reaches_collections_and_per_target_routes(
    client: AsyncClient, service: MagicMock
) -> None:
    client = _as(client, service, OrgRoleName.MEMBER)
    body = {"peer_id": "peer-1", "service_type": "https", "port": 443, "label": "Intranet"}
    responses = [
        await client.get(f"{_V1}/network-targets"),
        await client.get(f"{_V1}/network-targets/{_TARGET_ID}"),
        await client.get(f"{_V1}/network-connections/{_CONNECTION_ID}/targets"),
        await client.post(f"{_V1}/network-connections/{_CONNECTION_ID}/targets", json=body),
        await client.get(f"{_V1}/network-connections/{_CONNECTION_ID}/targets/{_TARGET_ID}"),
        await client.patch(
            f"{_V1}/network-connections/{_CONNECTION_ID}/targets/{_TARGET_ID}",
            json={"label": "Renamed"},
        ),
        await client.delete(f"{_V1}/network-connections/{_CONNECTION_ID}/targets/{_TARGET_ID}"),
    ]
    assert [r.status_code for r in responses] == [200, 200, 200, 201, 200, 200, 204]
    assert all(r.headers.get("cache-control") == "no-store" for r in responses)
    assert responses[0].json()["items"][0]["label"] == "Intranet"
    create_call = service.create.await_args
    assert create_call.kwargs["connection_id"] == _CONNECTION_ID
    assert create_call.kwargs["data"].allowed_actions == ["probe"]


@pytest.mark.security
async def test_viewer_is_refused_collections_but_not_the_per_target_route(
    client: AsyncClient, service: MagicMock
) -> None:
    """A viewer holding a grant on one target must reach the service, which
    resolves the grant; the collections stay gated on the role."""
    client = _as(client, service, OrgRoleName.VIEWER)
    assert (await client.get(f"{_V1}/network-targets")).status_code == 403
    body = {"peer_id": "peer-1", "service_type": "https", "port": 443, "label": "Intranet"}
    created = await client.post(f"{_V1}/network-connections/{_CONNECTION_ID}/targets", json=body)
    assert created.status_code == 403
    service.create.assert_not_awaited()
    assert (await client.get(f"{_V1}/network-targets/{_TARGET_ID}")).status_code == 200


async def test_invalid_target_shape_is_a_422(client: AsyncClient, service: MagicMock) -> None:
    client = _as(client, service, OrgRoleName.ADMIN)
    response = await client.post(
        f"{_V1}/network-connections/{_CONNECTION_ID}/targets",
        json={
            "peer_id": "peer-1",
            "service_type": "ssh",
            "port": 22,
            "label": "Shell",
            "allowed_actions": ["request"],
        },
    )
    assert response.status_code == 422
    service.create.assert_not_awaited()
