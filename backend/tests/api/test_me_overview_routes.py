"""The Overview routes hand the caller to the service, and answer in the page's shape."""

import uuid
from collections.abc import AsyncGenerator, Generator
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.api import deps
from app.core.config import settings
from app.core.permissions import AuthContext, OrgRoleName
from app.main import app
from app.schemas.overview import OverviewGroupRead, OverviewItem, OverviewRead

pytestmark = pytest.mark.anyio

CTX = AuthContext(user_id=uuid.uuid4(), organization_id=uuid.uuid4(), role=OrgRoleName.MEMBER)
ROOT = f"{settings.API_V1_STR}/me/overview"
GROUP = uuid.uuid4()
CHAT = uuid.uuid4()


@pytest.fixture
def service() -> Generator[AsyncMock]:
    page = OverviewRead(
        agent_id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        sorting="on",
        groups=[OverviewGroupRead(id=GROUP, name="Month end", reason="It closes the books.")],
        items=[
            OverviewItem(
                conversation_id=CHAT,
                title="Bank lines",
                status="needs_you",
                waiting_for="answer",
                is_task=True,
                group_id=GROUP,
                active_at=datetime.now(UTC),
            )
        ],
    )
    stand_in = AsyncMock()
    for method in (stand_in.read, stand_in.open, stand_in.choose_agent):
        method.return_value = page
    app.dependency_overrides[deps.get_overview_service] = lambda: stand_in
    app.dependency_overrides[deps.get_auth_context] = lambda: CTX
    yield stand_in
    app.dependency_overrides.clear()


@pytest.fixture
async def client(service: AsyncMock) -> AsyncGenerator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as opened:
        yield opened


async def test_reading_opening_and_choosing_answer_the_page(
    client: AsyncClient, service: AsyncMock
) -> None:
    agent_id = uuid.uuid4()
    for answer in (
        await client.get(ROOT),
        await client.post(f"{ROOT}/open"),
        await client.put(f"{ROOT}/agent", json={"agent_id": str(agent_id)}),
    ):
        assert answer.status_code == 200
        body = answer.json()
        assert body["groups"][0]["name"] == "Month end"
        assert body["items"][0]["group_id"] == str(GROUP)
        assert body["items"][0]["waiting_for"] == "answer"
    service.read.assert_awaited_once_with(CTX)
    service.open.assert_awaited_once_with(CTX)
    service.choose_agent.assert_awaited_once_with(CTX, agent_id)


async def test_moving_a_chat_names_the_group_or_none(
    client: AsyncClient, service: AsyncMock
) -> None:
    for group_id in (GROUP, None):
        answer = await client.put(
            f"{ROOT}/chats/{CHAT}/group",
            json={"group_id": None if group_id is None else str(group_id)},
        )
        assert answer.status_code == 204
        service.move.assert_awaited_with(CTX, CHAT, group_id)
    assert (await client.put(f"{ROOT}/chats/{CHAT}/group", json={})).status_code == 422
