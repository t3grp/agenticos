"""Network targets against real PostgreSQL: constraints, cascade, listing (#485)."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.network_connection import NetworkConnection
from app.db.models.network_target import NetworkTarget
from app.repositories import network_connection_repo
from app.repositories import network_target_repo as repo
from tests.integration.test_network_connection_constraints import _member, _org

pytestmark = pytest.mark.anyio


async def _parent(db: AsyncSession, org_id: uuid.UUID, owner_id: uuid.UUID) -> NetworkConnection:
    return await network_connection_repo.create(
        db, organization_id=org_id, owner_user_id=owner_id, scope="org", name="Office"
    )


async def _target(db: AsyncSession, parent: NetworkConnection, **changes) -> NetworkTarget:
    values = {
        "organization_id": parent.organization_id,
        "connection_id": parent.id,
        "owner_user_id": parent.owner_user_id,
        "peer_id": "peer-1",
        "hostname": "nas",
        "dns_name": None,
        "service_type": "https",
        "port": 443,
        "path_prefix": None,
        "allowed_actions": ["probe"],
        "label": "Intranet",
    }
    return await repo.create(db, **(values | changes))


async def test_create_defaults_private_and_lists_with_its_parent(db: AsyncSession) -> None:
    org, owner = await _org(db)
    parent = await _parent(db, org.id, owner.id)
    target = await _target(db, parent)
    assert target.visibility == "private"
    assert await repo.get_by_id(db, organization_id=org.id, target_id=target.id) is target
    assert await repo.get_by_id(db, organization_id=uuid.uuid4(), target_id=target.id) is None

    pairs, total = await repo.list_visible(
        db,
        organization_id=org.id,
        user_id=owner.id,
        see_all=False,
        owner_scope=True,
        shared_scope=False,
        visible_ids=[],
    )
    assert total == 1 and pairs[0][0].id == target.id and pairs[0][1].id == parent.id

    stranger = await _member(db, org)
    pairs, total = await repo.list_visible(
        db,
        organization_id=org.id,
        user_id=stranger.id,
        see_all=False,
        owner_scope=True,
        shared_scope=True,
        visible_ids=[],
    )
    assert (pairs, total) == ([], 0)
    pairs, total = await repo.list_visible(
        db,
        organization_id=org.id,
        user_id=stranger.id,
        see_all=False,
        owner_scope=False,
        shared_scope=False,
        visible_ids=[target.id],
        connection_id=parent.id,
    )
    assert total == 1
    # A see-all caller (an organization administrator, or the parent's
    # manager) lists the private target with no scope or grant at all.
    pairs, total = await repo.list_visible(
        db,
        organization_id=org.id,
        user_id=stranger.id,
        see_all=True,
        owner_scope=False,
        shared_scope=False,
        visible_ids=[],
    )
    assert total == 1 and pairs[0][0].id == target.id
    assert await repo.list_visible(
        db,
        organization_id=org.id,
        user_id=None,
        see_all=True,
        owner_scope=True,
        shared_scope=True,
        visible_ids=[],
    ) == ([], 0)
    with pytest.raises(ValueError, match="pagination"):
        await repo.list_visible(
            db,
            organization_id=org.id,
            user_id=owner.id,
            see_all=True,
            owner_scope=True,
            shared_scope=True,
            visible_ids=[],
            limit=101,
        )


async def test_update_and_delete_round_trip(db: AsyncSession) -> None:
    org, owner = await _org(db)
    parent = await _parent(db, org.id, owner.id)
    target = await _target(db, parent)
    updated = await repo.update(db, target=target, changes={"label": "Renamed", "port": 8443})
    assert updated.label == "Renamed" and updated.port == 8443
    await repo.delete(db, target=target)
    assert await repo.get_by_id(db, organization_id=org.id, target_id=target.id) is None


@pytest.mark.security
async def test_a_target_cannot_point_at_another_organizations_connection(
    db: AsyncSession,
) -> None:
    org, owner = await _org(db)
    other_org, other_owner = await _org(db)
    parent = await _parent(db, org.id, owner.id)
    with pytest.raises(IntegrityError):
        await _target(db, parent, organization_id=other_org.id, owner_user_id=other_owner.id)


@pytest.mark.parametrize(
    "changes",
    [
        {"visibility": "team"},
        {"service_type": "gopher"},
        {"port": 0},
        {"port": 65536},
        {"path_prefix": "relative"},
        {"path_prefix": "/a/../b"},
    ],
)
async def test_check_constraints_refuse_bad_rows(db: AsyncSession, changes) -> None:
    org, owner = await _org(db)
    parent = await _parent(db, org.id, owner.id)
    values = {
        "organization_id": org.id,
        "connection_id": parent.id,
        "owner_user_id": owner.id,
        "peer_id": "peer-1",
        "hostname": "nas",
        "service_type": "https",
        "port": 443,
        "label": "Intranet",
    }
    db.add(NetworkTarget(**(values | changes)))
    with pytest.raises(IntegrityError):
        await db.flush()


async def test_deleting_the_connection_cascades_to_targets(db: AsyncSession) -> None:
    org, owner = await _org(db)
    parent = await _parent(db, org.id, owner.id)
    target = await _target(db, parent)
    await db.delete(parent)
    await db.flush()
    remaining = await db.scalar(select(NetworkTarget.id).where(NetworkTarget.id == target.id))
    assert remaining is None
