"""Shared network targets: who may name, see, change and use one (#485).

Repositories are faked in memory, but access resolution is the real one:
role scopes and the grant table combine exactly as they do in production,
with `get_level`/`list_shared_ids` answering from the grants these tests
write through the real sharing service.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.api.routes.v1._sharing_loaders import load_network_connection, load_network_target
from app.core.config import settings
from app.core.exceptions import (
    AuthorizationError,
    BadRequestError,
    ConfigurationError,
    NotFoundError,
)
from app.core.permissions import AuthContext
from app.db.models.network_connection import NetworkConnection
from app.db.models.network_target import NetworkTarget
from app.db.models.resource_grant import GRANT_ORDER, GrantLevel, Visibility
from app.repositories import (
    group_repo,
    member_repo,
    network_connection_repo,
    network_target_repo,
    resource_grant_repo,
)
from app.schemas.network_target import (
    NetworkTargetCreate,
    NetworkTargetRequestCreate,
    NetworkTargetUpdate,
)
from app.services import sharing
from app.services.access import NETWORK_CONNECTION, NETWORK_TARGET
from app.services.network_connections import authority, targets
from app.services.network_connections.authority import authorize_target_use
from app.services.network_connections.targets import NetworkSharingGuard, NetworkTargetService
from app.services.sharing import ShareChange, SharingService
from tests.network_connection_fixtures import network_row

pytestmark = pytest.mark.anyio

_PEER = {
    "id": "peer-1",
    "hostname": "nas",
    "dns_name": "nas.example.ts.net.",
    "ips": ["100.90.0.1"],
    "online": True,
    "os": "linux",
}


def _target_row(parent: NetworkConnection, **changes) -> NetworkTarget:
    now = datetime.now(UTC)
    values = {
        "id": uuid4(),
        "organization_id": parent.organization_id,
        "connection_id": parent.id,
        "owner_user_id": parent.owner_user_id,
        "visibility": "private",
        "peer_id": "peer-1",
        "hostname": "nas",
        "dns_name": "nas.example.ts.net.",
        "service_type": "https",
        "port": 443,
        "path_prefix": None,
        "allowed_actions": ["probe", "request"],
        "label": "Intranet",
        "created_at": now,
        "updated_at": now,
    }
    return NetworkTarget(**(values | changes))


@pytest.fixture
def env(monkeypatch):
    org_id = uuid4()
    admin_id, member_id, other_id = uuid4(), uuid4(), uuid4()
    parent = network_row(
        organization_id=org_id,
        owner_user_id=admin_id,
        scope="org",
        visibility="org",
        name="Office",
        desired_state="active",
        auth_state="authenticated",
        state_payload="sealed",
        peers=[dict(_PEER)],
    )
    personal = network_row(
        organization_id=org_id, owner_user_id=member_id, scope="user", visibility="private"
    )
    connections = {parent.id: parent, personal.id: personal}
    rows: dict = {}
    grants: dict = {}  # (resource_type, resource_id, subject_user_id) -> GrantLevel
    group_grants: dict = {}  # (resource_type, resource_id, group_id) -> GrantLevel
    group_id = uuid4()
    group_members = {member_id}
    audited = AsyncMock()
    org = SimpleNamespace(tailscale_enabled=True)

    async def get_connection(_db, *, organization_id, connection_id, **_kw):
        row = connections.get(connection_id)
        return row if row is not None and row.organization_id == organization_id else None

    async def get_target(_db, *, organization_id, target_id, **_kw):
        row = rows.get(target_id)
        return row if row is not None and row.organization_id == organization_id else None

    async def create_target(_db, **kwargs):
        row = _target_row(parent, **kwargs)
        rows[row.id] = row
        return row

    async def update_target(_db, *, target, changes):
        for field, value in changes.items():
            setattr(target, field, value)
        return target

    async def delete_target(_db, *, target):
        rows.pop(target.id, None)

    async def list_visible(
        _db,
        *,
        organization_id,
        user_id,
        see_all,
        owner_scope,
        shared_scope,
        visible_ids,
        connection_id=None,
        skip=0,
        limit=50,
    ):
        if user_id is None:
            return [], 0
        pairs = []
        for row in rows.values():
            if row.organization_id != organization_id:
                continue
            if connection_id is not None and row.connection_id != connection_id:
                continue
            if not (
                see_all
                or (owner_scope and row.owner_user_id == user_id)
                or (shared_scope and row.visibility == "org")
                or row.id in visible_ids
            ):
                continue
            pairs.append((row, connections[row.connection_id]))
        return pairs[skip : skip + limit], len(pairs)

    async def get_level(_db, *, subject_user_id, resource_type, resource_id, **_kw):
        levels = [
            level
            for (kind, rid, subject), level in grants.items()
            if kind == resource_type and rid == resource_id and subject == subject_user_id
        ]
        if subject_user_id in group_members:
            levels += [
                level
                for (kind, rid, gid), level in group_grants.items()
                if kind == resource_type and rid == resource_id and gid == group_id
            ]
        return max(levels, key=GRANT_ORDER.__getitem__) if levels else None

    async def list_shared_ids(_db, *, subject_user_id, resource_type, minimum_level, **_kw):
        ids = {
            rid
            for (kind, rid, subject), level in grants.items()
            if kind == resource_type
            and subject == subject_user_id
            and GRANT_ORDER[level] >= GRANT_ORDER[minimum_level]
        }
        if subject_user_id in group_members:
            ids |= {
                rid
                for (kind, rid, gid), level in group_grants.items()
                if kind == resource_type
                and gid == group_id
                and GRANT_ORDER[level] >= GRANT_ORDER[minimum_level]
            }
        return list(ids)

    async def upsert(_db, *, subject_user_id, resource_type, resource_id, level, **_kw):
        grants[(resource_type, resource_id, subject_user_id)] = level
        return SimpleNamespace(
            subject_user_id=subject_user_id,
            subject_group_id=None,
            resource_type=resource_type,
            resource_id=resource_id,
            level=level.value,
            expires_at=None,
        )

    async def upsert_group(_db, *, subject_group_id, resource_type, resource_id, level, **_kw):
        group_grants[(resource_type, resource_id, subject_group_id)] = level
        return SimpleNamespace(
            subject_user_id=None,
            subject_group_id=subject_group_id,
            resource_type=resource_type,
            resource_id=resource_id,
            level=level.value,
            expires_at=None,
        )

    async def delete_grants(_db, *, resource_type, resource_id, **_kw):
        for store in (grants, group_grants):
            for key in [k for k in store if k[0] == resource_type and k[1] == resource_id]:
                del store[key]
        return 0

    monkeypatch.setattr(network_connection_repo, "get_by_id", get_connection)
    monkeypatch.setattr(network_target_repo, "get_by_id", get_target)
    monkeypatch.setattr(network_target_repo, "create", create_target)
    monkeypatch.setattr(network_target_repo, "update", update_target)
    monkeypatch.setattr(network_target_repo, "delete", delete_target)
    monkeypatch.setattr(network_target_repo, "list_visible", list_visible)
    monkeypatch.setattr(resource_grant_repo, "get_level", get_level)
    monkeypatch.setattr(resource_grant_repo, "list_shared_ids", list_shared_ids)
    monkeypatch.setattr(resource_grant_repo, "upsert", upsert)
    monkeypatch.setattr(resource_grant_repo, "upsert_for_group", upsert_group)
    monkeypatch.setattr(resource_grant_repo, "delete_for_resource", delete_grants)
    monkeypatch.setattr(targets, "record_audit", audited)
    monkeypatch.setattr(sharing, "record_audit", AsyncMock())
    monkeypatch.setattr(settings, "TAILSCALE_ENABLED", True)
    monkeypatch.setattr(authority.organization_repo, "get_by_id", AsyncMock(return_value=org))
    monkeypatch.setattr(
        member_repo,
        "get",
        AsyncMock(side_effect=lambda _db, *, user_id, **_kw: SimpleNamespace(user_id=user_id)),
    )
    monkeypatch.setattr(
        group_repo,
        "get",
        AsyncMock(
            side_effect=lambda _db, *, group_id, **_kw: SimpleNamespace(id=group_id, name="Ops")
        ),
    )
    monkeypatch.setattr(group_repo, "list_members", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        sharing,
        "NotificationService",
        lambda _db: SimpleNamespace(resource_shared=AsyncMock()),
    )

    db = MagicMock()
    db.flush = AsyncMock()
    db.add = MagicMock()
    return SimpleNamespace(
        db=db,
        service=NetworkTargetService(db),
        sharing=SharingService(db),
        parent=parent,
        personal=personal,
        rows=rows,
        grants=grants,
        group_grants=group_grants,
        group_id=group_id,
        group_members=group_members,
        org=org,
        audited=audited,
        admin=AuthContext(user_id=admin_id, organization_id=org_id, role="admin"),
        member=AuthContext(user_id=member_id, organization_id=org_id, role="member"),
        other=AuthContext(user_id=other_id, organization_id=org_id, role="member"),
        viewer=AuthContext(user_id=other_id, organization_id=org_id, role="viewer"),
        outsider=AuthContext(user_id=admin_id, organization_id=uuid4(), role="admin"),
    )


def _create_data(**changes) -> NetworkTargetCreate:
    values = {
        "peer_id": "peer-1",
        "service_type": "https",
        "port": 443,
        "label": "Intranet",
        "allowed_actions": ["probe", "request"],
    }
    return NetworkTargetCreate(**(values | changes))


async def _make(env, **changes):
    read = await env.service.create(
        env.admin, connection_id=env.parent.id, data=_create_data(**changes)
    )
    return env.rows[read.id], read


async def _share_pair(env, subject_id, level=GrantLevel.USE):
    """Share connection and target with a member, as an admin would."""
    target, _read = await _make(env)
    await env.sharing.share(
        env.admin,
        env.parent,
        resource_type=NETWORK_CONNECTION,
        subject_user_id=subject_id,
        level=level,
    )
    await env.sharing.share(
        env.admin, target, resource_type=NETWORK_TARGET, subject_user_id=subject_id, level=level
    )
    return target


class TestCreate:
    async def test_admin_creates_a_private_target_snapshotted_from_the_peer(self, env):
        target, read = await _make(env, hostname="typed.example", dns_name="typed.example")
        assert read.visibility == "private"
        assert read.hostname == "nas"
        assert read.dns_name == "nas.example.ts.net."
        assert read.owner_user_id == env.admin.user_id
        assert read.can_manage and read.can_use
        assert env.audited.await_args.kwargs["action"] == "network_target.created"
        assert target.allowed_actions == ["probe", "request"]

    async def test_personal_connection_refuses_targets(self, env):
        with pytest.raises(BadRequestError, match="organization"):
            await env.service.create(env.member, connection_id=env.personal.id, data=_create_data())

    async def test_someone_elses_personal_connection_reads_as_missing(self, env):
        with pytest.raises(NotFoundError):
            await env.service.create(env.admin, connection_id=env.personal.id, data=_create_data())

    async def test_member_without_manage_on_the_parent_cannot_create(self, env):
        with pytest.raises(NotFoundError):
            await env.service.create(env.member, connection_id=env.parent.id, data=_create_data())

    async def test_peer_outside_the_snapshot_is_refused(self, env):
        with pytest.raises(BadRequestError) as caught:
            await env.service.create(
                env.admin, connection_id=env.parent.id, data=_create_data(peer_id="peer-9")
            )
        assert caught.value.details["fields"][0]["field"] == "peer_id"

    async def test_org_parameter_off_refuses_creation(self, env):
        env.org.tailscale_enabled = False
        with pytest.raises(ConfigurationError):
            await env.service.create(env.admin, connection_id=env.parent.id, data=_create_data())

    async def test_cross_org_parent_reads_as_missing(self, env):
        with pytest.raises(NotFoundError):
            await env.service.create(env.outsider, connection_id=env.parent.id, data=_create_data())


class TestSchemaShape:
    @pytest.mark.parametrize(
        "changes",
        [
            {"port": 0},
            {"port": 65536},
            {"service_type": "ssh", "allowed_actions": ["request"]},
            {"service_type": "tcp", "allowed_actions": ["exec"]},
            {"allowed_actions": []},
            {"path_prefix": "relative"},
            {"path_prefix": "/a/../b"},
            # Probe alone is a legal ssh action, so this reaches the prefix rule.
            {"service_type": "ssh", "allowed_actions": ["probe"], "path_prefix": "/home"},
            {"service_type": "tcp", "allowed_actions": ["probe"], "path_prefix": "/raw"},
        ],
    )
    def test_refused_shapes(self, changes):
        with pytest.raises(ValidationError):
            _create_data(**changes)

    def test_request_body_is_text_or_base64_never_both_and_never_on_a_get(self):
        assert NetworkTargetRequestCreate(path="/api").method == "GET"
        assert NetworkTargetRequestCreate(method="POST", path="/api", body="x").body == "x"
        assert (
            NetworkTargetRequestCreate(method="POST", path="/api", body_b64="eA==").body_b64
            == "eA=="
        )
        for changes in (
            {"method": "POST", "body": "x", "body_b64": "eA=="},
            {"method": "GET", "body": "x"},
            {"method": "GET", "body_b64": "eA=="},
        ):
            with pytest.raises(ValidationError):
                NetworkTargetRequestCreate(path="/api", **changes)

    def test_default_action_is_probe_and_duplicates_collapse(self):
        data = NetworkTargetCreate(peer_id="p", service_type="tcp", port=9000, label="Raw")
        assert data.allowed_actions == ["probe"]
        assert _create_data(allowed_actions=["probe", "probe"]).allowed_actions == ["probe"]


class TestSharingAndAdmission:
    async def test_member_use_grants_see_and_are_admitted(self, env):
        target = await _share_pair(env, env.member.user_id)
        listed = await env.service.list_shared(env.member)
        assert [item.id for item in listed.items] == [target.id]
        assert listed.items[0].can_use and not listed.items[0].can_manage
        admitted = await authorize_target_use(env.db, env.member, target.id, "request")
        assert admitted.target is target and admitted.connection is env.parent

    async def test_no_grant_means_invisible_and_refused(self, env):
        target, _read = await _make(env)
        assert (await env.service.list_shared(env.member)).items == []
        with pytest.raises(NotFoundError):
            await env.service.get(env.member, target_id=target.id)
        with pytest.raises(AuthorizationError, match="not available"):
            await authorize_target_use(env.db, env.member, target.id, "probe")

    async def test_target_grant_without_connection_grant_admits_nothing(self, env):
        target, _read = await _make(env)
        await env.sharing.share(
            env.admin,
            target,
            resource_type=NETWORK_TARGET,
            subject_user_id=env.member.user_id,
            level=GrantLevel.USE,
        )
        listed = await env.service.list_shared(env.member)
        assert listed.items[0].can_use is False
        with pytest.raises(AuthorizationError):
            await authorize_target_use(env.db, env.member, target.id, "probe")

    async def test_group_grant_reaches_members_and_stops_when_they_leave(self, env):
        target, _read = await _make(env)
        for resource, kind in ((env.parent, NETWORK_CONNECTION), (target, NETWORK_TARGET)):
            await env.sharing.share_with_group(
                env.admin,
                resource,
                resource_type=kind,
                group_id=env.group_id,
                level=GrantLevel.USE,
            )
        assert [i.id for i in (await env.service.list_shared(env.member)).items] == [target.id]
        await authorize_target_use(env.db, env.member, target.id, "probe")
        env.group_members.clear()
        assert (await env.service.list_shared(env.member)).items == []
        with pytest.raises(AuthorizationError):
            await authorize_target_use(env.db, env.member, target.id, "probe")

    async def test_edit_grant_manages_but_use_grant_does_not(self, env):
        target = await _share_pair(env, env.member.user_id, level=GrantLevel.EDIT)
        read = await env.service.update(
            env.member, target_id=target.id, data=NetworkTargetUpdate(label="Renamed")
        )
        assert read.label == "Renamed" and read.can_manage

        # A use grant alone does not manage; note the member above also holds
        # edit on the parent, which manages every target under it, so this
        # half is a different member.
        target2, _read = await _make(env, label="Second")
        await env.sharing.share(
            env.admin,
            target2,
            resource_type=NETWORK_TARGET,
            subject_user_id=env.other.user_id,
            level=GrantLevel.USE,
        )
        with pytest.raises(NotFoundError):
            await env.service.update(
                env.other, target_id=target2.id, data=NetworkTargetUpdate(label="Nope")
            )

    @pytest.mark.parametrize("level", [GrantLevel.READ, GrantLevel.USE_ONLY, GrantLevel.EDIT_DATA])
    async def test_levels_other_than_use_or_edit_are_refused(self, env, level):
        target, _read = await _make(env)
        with pytest.raises(BadRequestError):
            await env.sharing.share(
                env.admin,
                target,
                resource_type=NETWORK_TARGET,
                subject_user_id=env.member.user_id,
                level=level,
            )
        with pytest.raises(BadRequestError):
            await env.sharing.share(
                env.admin,
                env.parent,
                resource_type=NETWORK_CONNECTION,
                subject_user_id=env.member.user_id,
                level=level,
            )

    async def test_team_visibility_is_refused(self, env):
        target, _read = await _make(env)
        with pytest.raises(BadRequestError):
            await env.sharing.set_visibility(
                env.admin, target, resource_type=NETWORK_TARGET, visibility=Visibility.TEAM
            )
        with pytest.raises(BadRequestError):
            await env.sharing.set_visibility(
                env.admin, env.parent, resource_type=NETWORK_CONNECTION, visibility=Visibility.TEAM
            )

    async def test_org_visibility_reaches_shared_scopes_without_a_grant(self, env):
        """The reason private is the default, pinned so it stays a choice."""
        target, _read = await _make(env)
        await env.sharing.set_visibility(
            env.admin, target, resource_type=NETWORK_TARGET, visibility=Visibility.ORG
        )
        operator = AuthContext(
            user_id=env.other.user_id,
            organization_id=env.parent.organization_id,
            role="operator",
        )
        assert [i.id for i in (await env.service.list_shared(operator)).items] == [target.id]

    async def test_personal_connection_cannot_be_shared_through_the_guard(self, env):
        guard = NetworkSharingGuard()
        with pytest.raises(BadRequestError):
            await guard.before_share(
                env.db,
                env.member,
                env.personal,
                ShareChange(subject_user_id=env.other.user_id, level=GrantLevel.USE),
            )

    async def test_loaders_refuse_personal_rows_as_missing(self, env):
        target, _read = await _make(env)
        db = MagicMock()
        rows = {env.personal.id: env.personal, target.id: target, env.parent.id: env.parent}
        db.get = AsyncMock(side_effect=lambda _model, row_id: rows.get(row_id))
        with pytest.raises(NotFoundError):
            await load_network_connection(db, env.personal.id, env.member)
        assert await load_network_target(db, target.id, env.admin) is target
        # A stray target under a personal connection is missing too.
        target.connection_id = env.personal.id
        with pytest.raises(NotFoundError):
            await load_network_target(db, target.id, env.admin)


class TestAdmissionRefusals:
    async def test_org_parameter_off_refuses_use(self, env):
        target = await _share_pair(env, env.member.user_id)
        env.org.tailscale_enabled = False
        with pytest.raises(AuthorizationError):
            await authorize_target_use(env.db, env.member, target.id, "probe")

    async def test_deployment_ceiling_off_refuses_use(self, env, monkeypatch):
        target = await _share_pair(env, env.member.user_id)
        monkeypatch.setattr(settings, "TAILSCALE_ENABLED", False)
        with pytest.raises(AuthorizationError):
            await authorize_target_use(env.db, env.member, target.id, "probe")

    async def test_action_the_target_does_not_allow_is_refused(self, env):
        target = await _share_pair(env, env.member.user_id)
        with pytest.raises(AuthorizationError):
            await authorize_target_use(env.db, env.member, target.id, "write")

    @pytest.mark.parametrize(
        "changes",
        [
            {"desired_state": "paused"},
            {"desired_state": "revoked"},
            {"auth_state": "expired"},
            {"state_payload": None},
            {"peers": []},
        ],
    )
    async def test_unlive_parent_or_missing_peer_is_refused(self, env, changes):
        target = await _share_pair(env, env.member.user_id)
        for field, value in changes.items():
            setattr(env.parent, field, value)
        with pytest.raises(AuthorizationError):
            await authorize_target_use(env.db, env.member, target.id, "probe")

    async def test_cross_org_and_missing_targets_refuse_identically(self, env):
        target = await _share_pair(env, env.member.user_id)
        with pytest.raises(AuthorizationError) as cross:
            await authorize_target_use(env.db, env.outsider, target.id, "probe")
        with pytest.raises(AuthorizationError) as missing:
            await authorize_target_use(env.db, env.member, uuid4(), "probe")
        assert cross.value.message == missing.value.message


class TestManage:
    async def test_parent_manager_lists_all_and_member_lists_visible(self, env):
        target, _read = await _make(env)
        await _make(env, label="Second")
        listed = await env.service.list_by_connection(env.admin, connection_id=env.parent.id)
        assert listed.total == 2
        # A member with use on the connection still sees no private target
        # that was not shared with them.
        await env.sharing.share(
            env.admin,
            env.parent,
            resource_type=NETWORK_CONNECTION,
            subject_user_id=env.member.user_id,
            level=GrantLevel.USE,
        )
        listed = await env.service.list_by_connection(env.member, connection_id=env.parent.id)
        assert listed.items == []
        await env.sharing.share(
            env.admin,
            target,
            resource_type=NETWORK_TARGET,
            subject_user_id=env.member.user_id,
            level=GrantLevel.USE,
        )
        listed = await env.service.list_by_connection(env.member, connection_id=env.parent.id)
        assert [i.id for i in listed.items] == [target.id]

    async def test_list_by_personal_or_cross_org_connection_is_missing(self, env):
        with pytest.raises(NotFoundError):
            await env.service.list_by_connection(env.member, connection_id=env.personal.id)
        with pytest.raises(NotFoundError):
            await env.service.list_by_connection(env.outsider, connection_id=env.parent.id)

    async def test_update_merged_shape_is_validated(self, env):
        target, _read = await _make(env)
        with pytest.raises(BadRequestError):
            await env.service.update(
                env.admin,
                target_id=target.id,
                data=NetworkTargetUpdate(service_type="ssh"),
            )
        read = await env.service.update(
            env.admin,
            target_id=target.id,
            data=NetworkTargetUpdate(
                service_type="ssh", port=22, allowed_actions=["probe", "exec"]
            ),
        )
        assert read.service_type == "ssh" and read.allowed_actions == ["probe", "exec"]
        assert env.audited.await_args.kwargs["action"] == "network_target.updated"

    async def test_update_peer_resnapshots_and_refuses_unknown_peer(self, env):
        target, _read = await _make(env)
        env.parent.peers = [dict(_PEER), {**_PEER, "id": "peer-2", "hostname": "db"}]
        read = await env.service.update(
            env.admin, target_id=target.id, data=NetworkTargetUpdate(peer_id="peer-2")
        )
        assert read.hostname == "db"
        with pytest.raises(BadRequestError):
            await env.service.update(
                env.admin, target_id=target.id, data=NetworkTargetUpdate(peer_id="peer-9")
            )

    async def test_update_with_no_changes_writes_nothing(self, env):
        target, _read = await _make(env)
        env.audited.reset_mock()
        read = await env.service.update(env.admin, target_id=target.id, data=NetworkTargetUpdate())
        assert read.id == target.id
        env.audited.assert_not_awaited()

    async def test_get_answers_for_the_owner_and_for_a_parent_manager(self, env):
        target, _read = await _make(env)
        read = await env.service.get(env.admin, target_id=target.id)
        assert read.id == target.id and read.can_manage

        # Managing the parent connection alone also sees its private targets,
        # even with no grant on the target itself.
        await env.sharing.share(
            env.admin,
            env.parent,
            resource_type=NETWORK_CONNECTION,
            subject_user_id=env.member.user_id,
            level=GrantLevel.EDIT,
        )
        read = await env.service.get(env.member, target_id=target.id, connection_id=env.parent.id)
        assert read.id == target.id and read.can_manage and not read.can_use

    async def test_update_hostname_dns_and_path_prefix_including_clearing(self, env):
        target, _read = await _make(env, path_prefix="/api")
        read = await env.service.update(
            env.admin,
            target_id=target.id,
            data=NetworkTargetUpdate(
                hostname="nas-2", dns_name="nas-2.example.ts.net.", path_prefix="/v2"
            ),
        )
        assert read.hostname == "nas-2"
        assert read.dns_name == "nas-2.example.ts.net."
        assert read.path_prefix == "/v2"
        assert env.audited.await_args.kwargs["details"]["fields"] == [
            "dns_name",
            "hostname",
            "path_prefix",
        ]

        # Explicit nulls clear the nullable fields rather than being ignored.
        read = await env.service.update(
            env.admin,
            target_id=target.id,
            data=NetworkTargetUpdate(dns_name=None, path_prefix=None),
        )
        assert read.dns_name is None and read.path_prefix is None
        assert read.hostname == "nas-2"

    async def test_delete_removes_grants_and_the_row(self, env):
        target = await _share_pair(env, env.member.user_id)
        await env.service.delete(env.admin, target_id=target.id)
        assert target.id not in env.rows
        assert not [k for k in env.grants if k[1] == target.id]
        assert env.audited.await_args.kwargs["action"] == "network_target.deleted"
        with pytest.raises(AuthorizationError):
            await authorize_target_use(env.db, env.member, target.id, "probe")

    async def test_cross_org_get_update_delete_read_as_missing(self, env):
        target, _read = await _make(env)
        with pytest.raises(NotFoundError):
            await env.service.get(env.outsider, target_id=target.id)
        with pytest.raises(NotFoundError):
            await env.service.update(
                env.outsider, target_id=target.id, data=NetworkTargetUpdate(label="Nope")
            )
        with pytest.raises(NotFoundError):
            await env.service.delete(env.outsider, target_id=target.id)

    async def test_wrong_connection_id_reads_as_missing(self, env):
        target, _read = await _make(env)
        with pytest.raises(NotFoundError):
            await env.service.get(env.admin, target_id=target.id, connection_id=uuid4())

    async def test_repr_names_the_service_not_the_peer(self, env):
        target, _read = await _make(env)
        assert "https" in repr(target) and "peer-1" not in repr(target)


class TestGuardAndAnonymousEdges:
    async def test_guard_adopt_and_stray_target_under_personal_parent(self, env):
        target, _read = await _make(env)
        guard = NetworkSharingGuard()
        target.owner_user_id = None
        await guard.adopt(env.db, env.admin, target)
        assert target.owner_user_id == env.admin.user_id
        target.connection_id = env.personal.id
        with pytest.raises(BadRequestError):
            await guard.before_share(
                env.db,
                env.admin,
                target,
                ShareChange(subject_user_id=env.member.user_id, level=GrantLevel.USE),
            )
        with pytest.raises(NotFoundError):
            await env.service.get(env.admin, target_id=target.id)

    @pytest.mark.security
    async def test_guard_refuses_team_visibility_on_a_share_change(self, env):
        target, _read = await _make(env)
        guard = NetworkSharingGuard()
        for resource in (target, env.parent):
            with pytest.raises(BadRequestError, match="private or organization-wide"):
                await guard.before_share(
                    env.db,
                    env.admin,
                    resource,
                    ShareChange(visibility=Visibility.TEAM, level=GrantLevel.USE),
                )

    async def test_anonymous_context_lists_nothing(self, env):
        await _make(env)
        anonymous = AuthContext(user_id=None, organization_id=env.parent.organization_id, role="")
        assert (await env.service.list_shared(anonymous)).items == []
        with pytest.raises(AuthorizationError):
            await authorize_target_use(env.db, anonymous, uuid4(), "probe")

    def test_shape_problem_names_empty_actions(self):
        from app.schemas.network_target import target_shape_problem

        assert target_shape_problem(service_type="https", allowed_actions=[], path_prefix=None)
        assert (
            target_shape_problem(
                service_type="https", allowed_actions=["probe"], path_prefix="/api"
            )
            is None
        )


async def test_a_missing_network_target_is_reported_as_not_found(env):
    """A stray id answers exactly as a personal connection's target does."""
    db = MagicMock()
    db.get = AsyncMock(return_value=None)
    with pytest.raises(NotFoundError, match="Network target not found"):
        await load_network_target(db, uuid4(), env.admin)
