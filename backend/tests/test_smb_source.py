"""SMB bindings retain a real member's authority, never an identity in config."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.core import permissions
from app.core.exceptions import AuthorizationError, BadRequestError
from app.core.permissions import AuthContext, Perm, Scope
from app.db.models.network_connection import NetworkConnection
from app.db.models.sync_source import SyncSource
from app.schemas.sync_source import SyncSourceClone, SyncSourceCreate, SyncSourceUpdate
from app.services import smb_source, sync_source
from app.services.access import NETWORK_CONNECTION
from app.services.smb_source import (
    authorize_smb_binding,
    authorize_smb_source,
    require_smb_source_management,
)
from app.services.sync_source import SyncSourceService
from app.worker import jobs

pytestmark = [pytest.mark.anyio, pytest.mark.security]


@pytest.fixture
def binding(monkeypatch):
    ctx = AuthContext(user_id=uuid4(), organization_id=uuid4(), role="owner")
    connection = NetworkConnection(
        id=uuid4(),
        organization_id=ctx.organization_id,
        scope="org",
        desired_state="active",
        auth_state="authenticated",
        state_payload="sealed",
        peers=[{"id": "peer-1"}],
    )
    config = {
        "connection_id": str(connection.id),
        "peer_id": "peer-1",
        "share": "documents",
    }
    source = SyncSource(
        id=uuid4(),
        name="Finance",
        connector_type="smb",
        organization_id=ctx.organization_id,
        config=config,
        network_binding_user_id=ctx.user_id,
        collection_name="finance",
        knowledge_base_id=uuid4(),
        secret_id=uuid4(),
        connected_account_id=None,
        organizational_unit=None,
        sync_mode="full",
        schedule_minutes=1440,
        is_active=True,
        last_sync_at=None,
        last_sync_status=None,
        last_error=None,
        created_at=None,
        updated_at=None,
    )
    db = AsyncMock()
    lookup = AsyncMock(return_value=connection)
    access = AsyncMock(return_value=True)
    secret_lookup = AsyncMock(
        return_value=SimpleNamespace(kind="smb_account", usage_scope="organization")
    )
    member = AsyncMock(return_value=ctx)
    monkeypatch.setattr(smb_source.network_connection_repo, "get_by_id", lookup)
    monkeypatch.setattr(smb_source, "resolve_access", access)
    monkeypatch.setattr(smb_source.organization_secret_repo, "get", secret_lookup)
    monkeypatch.setattr(smb_source, "member_context", member)
    return SimpleNamespace(
        ctx=ctx,
        connection=connection,
        config=config,
        source=source,
        db=db,
        lookup=lookup,
        access=access,
        secret_lookup=secret_lookup,
        member=member,
    )


async def test_binding_looks_up_only_the_callers_tenant_and_checks_resource_use(binding):
    assert (
        await authorize_smb_binding(binding.db, binding.config, binding.ctx) is binding.connection
    )
    binding.lookup.assert_awaited_once_with(
        binding.db,
        organization_id=binding.ctx.organization_id,
        connection_id=binding.connection.id,
        fresh=True,
    )
    binding.access.assert_awaited_once_with(
        binding.db,
        binding.ctx,
        binding.connection,
        Perm.NETWORKS_USE,
        resource_type=NETWORK_CONNECTION,
    )


@pytest.mark.parametrize("refusal", ["missing", "other_org", "personal", "permission", "subject"])
async def test_binding_refuses_unowned_or_unusable_connections(binding, refusal):
    if refusal == "missing":
        binding.lookup.return_value = None
    elif refusal == "other_org":
        binding.connection.organization_id = uuid4()
    elif refusal == "personal":
        binding.connection.scope = "user"
    elif refusal == "permission":
        binding.access.return_value = False
    else:
        binding.ctx = AuthContext(
            user_id=None, organization_id=binding.ctx.organization_id, role="owner"
        )
    with pytest.raises(AuthorizationError):
        await authorize_smb_binding(binding.db, binding.config, binding.ctx)


@pytest.mark.parametrize("state", ["paused", "revoked", "signed_out", "no_state", "missing_peer"])
async def test_binding_refuses_a_connection_that_cannot_read_the_selected_peer(binding, state):
    if state in {"paused", "revoked"}:
        binding.connection.desired_state = state
    elif state == "signed_out":
        binding.connection.auth_state = "expired"
    elif state == "no_state":
        binding.connection.state_payload = None
    else:
        binding.connection.peers = []
    with pytest.raises(BadRequestError):
        await authorize_smb_binding(binding.db, binding.config, binding.ctx)


@pytest.mark.parametrize(
    "config", [{}, {"connection_id": "invalid"}, {"connection_id": str(uuid4())}]
)
async def test_binding_refuses_a_missing_connection_or_peer_before_lookup(binding, config):
    with pytest.raises(BadRequestError):
        await authorize_smb_binding(binding.db, config, binding.ctx)
    binding.lookup.assert_not_awaited()


async def test_runtime_uses_the_stored_binder_and_ignores_a_config_identity(binding):
    binding.source.config = {**binding.config, "network_binding_user_id": str(uuid4())}
    assert await authorize_smb_source(binding.db, binding.source) is binding.connection
    binding.member.assert_awaited_once_with(
        binding.db,
        organization_id=binding.source.organization_id,
        user_id=binding.source.network_binding_user_id,
    )


@pytest.mark.parametrize("refusal", ["unbound", "removed_member", "removed_permission"])
async def test_runtime_stops_when_the_original_member_loses_authority(binding, refusal):
    if refusal == "unbound":
        binding.source.network_binding_user_id = None
    elif refusal == "removed_member":
        binding.member.return_value = None
    else:
        binding.access.return_value = False
    with pytest.raises(AuthorizationError):
        await authorize_smb_source(binding.db, binding.source)
    if refusal == "unbound":
        binding.member.assert_not_awaited()
    if refusal != "removed_permission":
        binding.lookup.assert_not_awaited()


@pytest.mark.parametrize("refusal", ["missing", "wrong_kind", "personal", "permission_removed"])
async def test_runtime_rechecks_the_original_binders_vault_secret_access(binding, refusal):
    if refusal == "missing":
        binding.secret_lookup.return_value = None
    elif refusal == "wrong_kind":
        binding.secret_lookup.return_value.kind = "api_key"
    elif refusal == "personal":
        binding.secret_lookup.return_value.usage_scope = "personal"
    else:
        binding.access.side_effect = lambda _db, _ctx, _secret, permission, **_kwargs: (
            permission is not Perm.SECRETS_VIEW
        )

    with pytest.raises(AuthorizationError, match="Vault credential"):
        await authorize_smb_source(binding.db, binding.source)
    binding.lookup.assert_not_awaited()


async def test_runtime_refuses_a_source_without_a_vault_secret(binding):
    binding.source.secret_id = None
    with pytest.raises(AuthorizationError, match="Vault credential"):
        await authorize_smb_source(binding.db, binding.source)
    binding.secret_lookup.assert_not_awaited()
    binding.lookup.assert_not_awaited()


@pytest.fixture
def service(binding, monkeypatch):
    svc = SyncSourceService(binding.db)
    monkeypatch.setattr(svc, "get_source", AsyncMock(return_value=binding.source))
    monkeypatch.setattr(svc, "_target", AsyncMock(return_value=binding.source.knowledge_base_id))
    monkeypatch.setattr(svc, "_record", AsyncMock())
    monkeypatch.setattr(sync_source, "resolve_access", AsyncMock(return_value=True))
    monkeypatch.setattr(
        sync_source.organization_secret_repo,
        "get",
        AsyncMock(
            return_value=SimpleNamespace(
                kind="smb_account", hint="1234", usage_scope="organization"
            )
        ),
    )

    async def create(db, **fields):
        return SyncSource(
            id=uuid4(),
            **fields,
            is_active=True,
            last_sync_at=None,
            last_sync_status=None,
            last_error=None,
            created_at=None,
        )

    async def update(db, source_id, **fields):
        for key, value in fields.items():
            setattr(binding.source, key, value)
        return binding.source

    binding.create = AsyncMock(side_effect=create)
    binding.update = AsyncMock(side_effect=update)
    binding.enqueue = AsyncMock(return_value=uuid4())
    binding.log = SimpleNamespace(id=uuid4())
    binding.create_log = AsyncMock(return_value=binding.log)
    monkeypatch.setattr(sync_source.sync_source_repo, "create", binding.create)
    monkeypatch.setattr(sync_source.sync_source_repo, "update", binding.update)
    monkeypatch.setattr(sync_source.sync_log_repo, "create", binding.create_log)
    monkeypatch.setattr(sync_source, "enqueue", binding.enqueue)
    return svc


async def test_create_stores_the_authorizing_member_outside_config_and_defaults_to_nightly(
    binding, service
):
    result = await service.create_source(
        SyncSourceCreate(
            name="Finance",
            connector_type="smb",
            config=binding.config,
            secret_id=binding.source.secret_id,
        ),
        ctx=binding.ctx,
    )
    fields = binding.create.call_args.kwargs
    assert fields["network_binding_user_id"] == binding.ctx.user_id
    assert fields["schedule_minutes"] == result.schedule_minutes == 1440
    assert fields["config"] == binding.config
    assert fields["secret_id"] == binding.source.secret_id
    assert "network_binding_user_id" not in result.model_dump()


async def test_clone_checks_the_new_binder_instead_of_copying_the_old_members_authority(
    binding, service
):
    binding.source.network_binding_user_id = uuid4()
    await service.clone_source(
        str(binding.source.id),
        SyncSourceClone(collection_name="finance_copy"),
        ctx=binding.ctx,
        knowledge_base=SimpleNamespace(),
    )
    assert binding.create.call_args.kwargs["network_binding_user_id"] == binding.ctx.user_id
    binding.access.assert_awaited_once()


@pytest.mark.parametrize("prepared", [False, True])
async def test_update_rebinds_to_the_current_authorized_member(binding, service, prepared):
    binding.source.network_binding_user_id = uuid4()
    data = SyncSourceUpdate(name="Renamed")
    checked = (
        await service.prepare_update(str(binding.source.id), data, ctx=binding.ctx)
        if prepared
        else None
    )
    await service.update_source(str(binding.source.id), data, ctx=binding.ctx, prepared=checked)
    assert binding.source.network_binding_user_id == binding.ctx.user_id
    assert binding.source.name == "Renamed"


@pytest.mark.parametrize("operation", ["create", "clone", "update", "prepared", "manual"])
async def test_all_mutations_and_manual_runs_refuse_network_permission_removal(
    binding, service, operation
):
    data = SyncSourceUpdate(name="Renamed")
    checked = (
        await service.prepare_update(str(binding.source.id), data, ctx=binding.ctx)
        if operation == "prepared"
        else None
    )
    binding.access.return_value = False
    with pytest.raises(AuthorizationError):
        if operation == "create":
            await service.create_source(
                SyncSourceCreate(name="Finance", connector_type="smb", config=binding.config),
                ctx=binding.ctx,
            )
        elif operation == "clone":
            await service.clone_source(
                str(binding.source.id),
                SyncSourceClone(collection_name="finance_copy"),
                ctx=binding.ctx,
                knowledge_base=SimpleNamespace(),
            )
        elif operation in {"update", "prepared"}:
            await service.update_source(
                str(binding.source.id), data, ctx=binding.ctx, prepared=checked
            )
        else:
            await service.trigger_sync(
                str(binding.source.id), user_id=binding.ctx.user_id, ctx=binding.ctx
            )
    binding.create.assert_not_awaited()
    binding.update.assert_not_awaited()
    binding.create_log.assert_not_awaited()
    binding.enqueue.assert_not_awaited()


@pytest.mark.parametrize("role", ["member", "builder", "operator"])
@pytest.mark.parametrize("operation", ["create", "clone", "update", "trigger"])
async def test_smb_source_management_refuses_roles_without_org_wide_secret_management(
    binding, service, role, operation
):
    binding.ctx = AuthContext(
        user_id=binding.ctx.user_id,
        organization_id=binding.ctx.organization_id,
        role=role,
    )
    with pytest.raises(AuthorizationError, match="organization-wide Vault secret management"):
        if operation == "create":
            await service.create_source(
                SyncSourceCreate(name="Finance", connector_type="smb", config=binding.config),
                ctx=binding.ctx,
            )
        elif operation == "clone":
            await service.clone_source(
                str(binding.source.id),
                SyncSourceClone(collection_name="finance_copy"),
                ctx=binding.ctx,
                knowledge_base=SimpleNamespace(),
            )
        elif operation == "update":
            await service.update_source(
                str(binding.source.id), SyncSourceUpdate(name="Renamed"), ctx=binding.ctx
            )
        else:
            await service.trigger_sync(
                str(binding.source.id), user_id=binding.ctx.user_id, ctx=binding.ctx
            )
    binding.create.assert_not_awaited()
    binding.update.assert_not_awaited()
    binding.create_log.assert_not_awaited()
    binding.enqueue.assert_not_awaited()


@pytest.mark.parametrize("role", ["owner", "admin"])
@pytest.mark.parametrize("operation", ["create", "clone", "update", "trigger"])
async def test_owner_and_admin_can_manage_smb_sources(binding, service, role, operation):
    binding.ctx = AuthContext(
        user_id=binding.ctx.user_id,
        organization_id=binding.ctx.organization_id,
        role=role,
    )
    if operation == "create":
        await service.create_source(
            SyncSourceCreate(name="Finance", connector_type="smb", config=binding.config),
            ctx=binding.ctx,
        )
        binding.create.assert_awaited_once()
    elif operation == "clone":
        await service.clone_source(
            str(binding.source.id),
            SyncSourceClone(collection_name="finance_copy"),
            ctx=binding.ctx,
            knowledge_base=SimpleNamespace(),
        )
        binding.create.assert_awaited_once()
    elif operation == "update":
        await service.update_source(
            str(binding.source.id), SyncSourceUpdate(name="Renamed"), ctx=binding.ctx
        )
        binding.update.assert_awaited_once()
    else:
        await service.trigger_sync(
            str(binding.source.id), user_id=binding.ctx.user_id, ctx=binding.ctx
        )
        binding.create_log.assert_awaited_once()
        binding.enqueue.assert_awaited_once()


def test_smb_source_management_requires_org_wide_secret_management(monkeypatch):
    for role in ("member", "builder", "operator"):
        with pytest.raises(AuthorizationError):
            require_smb_source_management(
                AuthContext(user_id=uuid4(), organization_id=uuid4(), role=role)
            )
    for role in ("owner", "admin"):
        require_smb_source_management(
            AuthContext(user_id=uuid4(), organization_id=uuid4(), role=role)
        )

    monkeypatch.setitem(permissions.ROLE_PERMS, "custom", {Perm.SECRETS_EDIT: Scope.ALL})
    require_smb_source_management(
        AuthContext(user_id=uuid4(), organization_id=uuid4(), role="custom")
    )


async def test_custom_role_with_org_wide_secret_management_can_create_smb_source(
    binding, service, monkeypatch
):
    monkeypatch.setitem(
        permissions.ROLE_PERMS,
        "custom",
        {
            Perm.SECRETS_VIEW: Scope.ALL,
            Perm.SECRETS_EDIT: Scope.ALL,
            Perm.COLLECTIONS_EDIT: Scope.ALL,
            Perm.NETWORKS_USE: Scope.ALL,
        },
    )
    binding.ctx = AuthContext(
        user_id=binding.ctx.user_id,
        organization_id=binding.ctx.organization_id,
        role="custom",
    )
    await service.create_source(
        SyncSourceCreate(
            name="Finance",
            connector_type="smb",
            config=binding.config,
            collection_name="finance",
        ),
        ctx=binding.ctx,
    )
    binding.create.assert_awaited_once()


async def test_manual_run_checks_both_request_scopes_and_the_stored_binder(binding, service):
    limited = AuthContext(
        user_id=binding.ctx.user_id,
        organization_id=binding.ctx.organization_id,
        role="owner",
        key_scopes=frozenset({Perm.COLLECTIONS_EDIT}),
    )
    binding.access.side_effect = lambda db, ctx, *args, **kwargs: ctx.key_allows(Perm.NETWORKS_USE)
    with pytest.raises(AuthorizationError):
        await service.trigger_sync(str(binding.source.id), user_id=limited.user_id, ctx=limited)
    binding.member.assert_not_awaited()
    binding.enqueue.assert_not_awaited()


@pytest.mark.parametrize("prepared", [False, True])
@pytest.mark.parametrize("state", ["paused", "revoked", "signed_out", "permission_removed"])
async def test_source_pause_does_not_need_a_working_network_or_transfer_authority(
    binding, service, prepared, state
):
    original_binder = uuid4()
    binding.source.network_binding_user_id = original_binder
    if state == "permission_removed":
        binding.access.return_value = False
    elif state == "signed_out":
        binding.connection.auth_state = "not_connected"
    else:
        binding.connection.desired_state = state
    data = SyncSourceUpdate(is_active=False)
    checked = (
        await service.prepare_update(str(binding.source.id), data, ctx=binding.ctx)
        if prepared
        else None
    )
    await service.update_source(str(binding.source.id), data, ctx=binding.ctx, prepared=checked)
    assert binding.source.is_active is False
    assert binding.source.network_binding_user_id == original_binder
    binding.access.assert_not_awaited()


async def test_resuming_a_source_still_requires_network_authority(binding, service):
    binding.source.is_active = False
    binding.access.return_value = False
    with pytest.raises(AuthorizationError):
        await service.update_source(
            str(binding.source.id), SyncSourceUpdate(is_active=True), ctx=binding.ctx
        )
    assert binding.source.is_active is False


async def test_manual_smb_sync_is_queued_in_the_network_pool_without_automatic_retry(
    binding, service
):
    await service.trigger_sync(str(binding.source.id), user_id=binding.ctx.user_id, ctx=binding.ctx)
    args, options = binding.enqueue.call_args
    assert args[0] is binding.db
    assert args[1] is jobs.SYNC_SMB_SOURCE
    assert args[2] == jobs.SyncConnectorSource(
        source_id=binding.source.id, sync_log_id=binding.log.id
    )
    assert jobs.SYNC_SMB_SOURCE.pool is jobs.Pool.INGEST
    assert jobs.SYNC_SMB_SOURCE.max_attempts == 1
    assert (
        options["dedupe_key"]
        == options["concurrency_key"]
        == jobs.sync_source_key(binding.source.id)
    )
    assert options["organization_id"] == binding.source.organization_id
    assert [call.args[3] for call in binding.access.await_args_list] == [
        Perm.NETWORKS_USE,
        Perm.SECRETS_VIEW,
        Perm.NETWORKS_USE,
    ]
