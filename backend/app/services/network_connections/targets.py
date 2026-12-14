"""Shared network targets: named services on an org connection's peers (#485).

An administrator who manages an organization connection names a service on
one of its devices; members and groups reach it through the generic grant
table at `use` (may open it) or `edit` (may also change and re-share it).
`read` is refused by the sharing guard: seeing a target's shape without
being able to use it is not a level this resource has, and a `read` grant
would silently satisfy `networks:view` while admitting nothing.

Admission is the pair, never one row: `networks:use` on the target and on
its parent connection. Sharing a target therefore goes with sharing the
connection at `use`, which is why connections are shareable too - org scope
only, a personal connection is nobody else's to share or to hang targets on.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.exceptions import BadRequestError, ConfigurationError, NotFoundError
from app.core.field_errors import refused_field
from app.core.permissions import AuthContext, Perm, Scope
from app.db.models.network_connection import NetworkConnection, NetworkPeerPayload
from app.db.models.network_target import NetworkTarget
from app.db.models.resource_grant import GrantLevel, Visibility
from app.repositories import network_connection_repo, network_target_repo, resource_grant_repo
from app.schemas.network_target import (
    NetworkTargetCreate,
    NetworkTargetList,
    NetworkTargetRead,
    NetworkTargetUpdate,
    target_shape_problem,
)
from app.services.access import (
    NETWORK_CONNECTION,
    NETWORK_TARGET,
    OwnedResource,
    accessible_ids,
    resolve_access,
    visible_resource_ids,
)
from app.services.network_connections.authority import tailscale_enabled_for_org
from app.services.sharing import Deferred, ShareChange, register_sharing_guard

_NOT_FOUND = "Network target not found"


class NetworkTargetService:
    """Administer and list one organization's shared targets."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def _parent(self, ctx: AuthContext, connection_id: UUID) -> NetworkConnection:
        row = await network_connection_repo.get_by_id(
            self.db, organization_id=ctx.organization_id, connection_id=connection_id
        )
        if row is None:
            raise NotFoundError(
                message="Network connection not found", details={"connection_id": connection_id}
            )
        return row

    async def _org_parent_managed(self, ctx: AuthContext, connection_id: UUID) -> NetworkConnection:
        """The parent, when targets may be written under it by this caller."""
        row = await self._parent(ctx, connection_id)
        if row.scope != "org":
            if row.owner_user_id == ctx.user_id:
                raise BadRequestError(message="Targets need an organization network connection")
            raise NotFoundError(
                message="Network connection not found", details={"connection_id": connection_id}
            )
        if not await resolve_access(
            self.db, ctx, row, Perm.NETWORKS_MANAGE, resource_type=NETWORK_CONNECTION
        ):
            raise NotFoundError(
                message="Network connection not found", details={"connection_id": connection_id}
            )
        return row

    @staticmethod
    def _peer(parent: NetworkConnection, peer_id: str) -> NetworkPeerPayload:
        for peer in parent.peers:
            if peer.get("id") == peer_id:
                return peer
        raise refused_field("peer_id", "Choose a device this connection can currently see")

    async def _reads(
        self, ctx: AuthContext, pairs: list[tuple[NetworkTarget, NetworkConnection]]
    ) -> list[NetworkTargetRead]:
        """Project rows with `can_use`/`can_manage` resolved for the pair."""
        if not pairs:
            return []
        targets = [target for target, _ in pairs]
        parents = list({parent.id: parent for _, parent in pairs}.values())
        use_targets = await accessible_ids(
            self.db, ctx, targets, Perm.NETWORKS_USE, resource_type=NETWORK_TARGET
        )
        edit_targets = await accessible_ids(
            self.db, ctx, targets, Perm.NETWORKS_MANAGE, resource_type=NETWORK_TARGET
        )
        use_parents = await accessible_ids(
            self.db, ctx, parents, Perm.NETWORKS_USE, resource_type=NETWORK_CONNECTION
        )
        manage_parents = await accessible_ids(
            self.db, ctx, parents, Perm.NETWORKS_MANAGE, resource_type=NETWORK_CONNECTION
        )
        reads = []
        for target, parent in pairs:
            read = NetworkTargetRead.model_validate(target)
            reads.append(
                read.model_copy(
                    update={
                        "can_use": target.id in use_targets and parent.id in use_parents,
                        "can_manage": target.id in edit_targets or parent.id in manage_parents,
                    }
                )
            )
        return reads

    async def _read(
        self, ctx: AuthContext, target: NetworkTarget, parent: NetworkConnection
    ) -> NetworkTargetRead:
        return (await self._reads(ctx, [(target, parent)]))[0]

    async def _load(
        self, ctx: AuthContext, target_id: UUID, connection_id: UUID | None = None
    ) -> tuple[NetworkTarget, NetworkConnection]:
        target = await network_target_repo.get_by_id(
            self.db, organization_id=ctx.organization_id, target_id=target_id
        )
        if target is None or (connection_id is not None and target.connection_id != connection_id):
            raise NotFoundError(message=_NOT_FOUND, details={"target_id": target_id})
        parent = await network_connection_repo.get_by_id(
            self.db, organization_id=ctx.organization_id, connection_id=target.connection_id
        )
        if parent is None or parent.scope != "org":
            raise NotFoundError(message=_NOT_FOUND, details={"target_id": target_id})
        return target, parent

    async def _visible(
        self, ctx: AuthContext, target_id: UUID, connection_id: UUID | None = None
    ) -> tuple[NetworkTarget, NetworkConnection]:
        """The pair, when the caller may see the target at all."""
        target, parent = await self._load(ctx, target_id, connection_id)
        if not (
            await resolve_access(
                self.db, ctx, target, Perm.NETWORKS_VIEW, resource_type=NETWORK_TARGET
            )
            or await resolve_access(
                self.db, ctx, parent, Perm.NETWORKS_MANAGE, resource_type=NETWORK_CONNECTION
            )
        ):
            raise NotFoundError(message=_NOT_FOUND, details={"target_id": target_id})
        return target, parent

    async def _manageable(
        self, ctx: AuthContext, target_id: UUID, connection_id: UUID | None = None
    ) -> tuple[NetworkTarget, NetworkConnection]:
        """The pair, when the caller may change the target: `edit` on it, or
        management of its parent connection."""
        target, parent = await self._load(ctx, target_id, connection_id)
        if not (
            await resolve_access(
                self.db, ctx, target, Perm.NETWORKS_MANAGE, resource_type=NETWORK_TARGET
            )
            or await resolve_access(
                self.db, ctx, parent, Perm.NETWORKS_MANAGE, resource_type=NETWORK_CONNECTION
            )
        ):
            raise NotFoundError(message=_NOT_FOUND, details={"target_id": target_id})
        return target, parent

    async def list_shared(
        self, ctx: AuthContext, *, skip: int = 0, limit: int = 50
    ) -> NetworkTargetList:
        """Targets this caller may use: their own, org-visible under their
        scope, and those shared with them or their groups at `use` or above."""
        scope = ctx.scope_for(Perm.NETWORKS_USE)
        visible = await visible_resource_ids(
            self.db, ctx, resource_type=NETWORK_TARGET, perm=Perm.NETWORKS_USE
        )
        pairs, total = await network_target_repo.list_visible(
            self.db,
            organization_id=ctx.organization_id,
            user_id=ctx.user_id,
            see_all=scope >= Scope.ALL,
            owner_scope=scope >= Scope.OWN,
            shared_scope=scope >= Scope.SHARED,
            visible_ids=visible or [],
            skip=skip,
            limit=limit,
        )
        return NetworkTargetList(items=await self._reads(ctx, pairs), total=total)

    async def list_by_connection(
        self,
        ctx: AuthContext,
        *,
        connection_id: UUID,
        skip: int = 0,
        limit: int = 50,
    ) -> NetworkTargetList:
        """One connection's targets. Whoever manages the connection sees them
        all - a private target its creator never shared is still theirs to
        administer - and anyone else who may view the connection sees the
        targets visible to them."""
        parent = await self._parent(ctx, connection_id)
        if parent.scope != "org" or not await resolve_access(
            self.db, ctx, parent, Perm.NETWORKS_VIEW, resource_type=NETWORK_CONNECTION
        ):
            raise NotFoundError(
                message="Network connection not found", details={"connection_id": connection_id}
            )
        manages = await resolve_access(
            self.db, ctx, parent, Perm.NETWORKS_MANAGE, resource_type=NETWORK_CONNECTION
        )
        scope = ctx.scope_for(Perm.NETWORKS_VIEW)
        visible = await visible_resource_ids(
            self.db, ctx, resource_type=NETWORK_TARGET, perm=Perm.NETWORKS_VIEW
        )
        pairs, total = await network_target_repo.list_visible(
            self.db,
            organization_id=ctx.organization_id,
            user_id=ctx.user_id,
            see_all=manages or scope >= Scope.ALL,
            owner_scope=scope >= Scope.OWN,
            shared_scope=scope >= Scope.SHARED,
            visible_ids=visible or [],
            connection_id=connection_id,
            skip=skip,
            limit=limit,
        )
        return NetworkTargetList(items=await self._reads(ctx, pairs), total=total)

    async def get(
        self, ctx: AuthContext, *, target_id: UUID, connection_id: UUID | None = None
    ) -> NetworkTargetRead:
        target, parent = await self._visible(ctx, target_id, connection_id)
        return await self._read(ctx, target, parent)

    async def create(
        self, ctx: AuthContext, *, connection_id: UUID, data: NetworkTargetCreate
    ) -> NetworkTargetRead:
        """Name a service on a peer. Private until shared; nothing is opened."""
        parent = await self._org_parent_managed(ctx, connection_id)
        if not await tailscale_enabled_for_org(self.db, ctx.organization_id):
            raise ConfigurationError(message="Tailscale is not enabled for this organization")
        peer = self._peer(parent, data.peer_id)
        dns_name = peer.get("dns_name")
        target = await network_target_repo.create(
            self.db,
            organization_id=ctx.organization_id,
            connection_id=parent.id,
            owner_user_id=ctx.subject_id,
            peer_id=data.peer_id,
            hostname=str(peer.get("hostname") or ""),
            dns_name=dns_name if isinstance(dns_name, str) else None,
            service_type=data.service_type,
            port=data.port,
            path_prefix=data.path_prefix,
            allowed_actions=list(data.allowed_actions),
            label=data.label,
        )
        await self._audit(ctx, target, "created", {"service_type": target.service_type})
        return await self._read(ctx, target, parent)

    async def update(
        self,
        ctx: AuthContext,
        *,
        target_id: UUID,
        data: NetworkTargetUpdate,
        connection_id: UUID | None = None,
    ) -> NetworkTargetRead:
        """Edit a target. Allowed while the org parameter is off, like pausing
        a connection: turning the feature off must not strand its cleanup."""
        target, parent = await self._manageable(ctx, target_id, connection_id)
        changes: network_target_repo.NetworkTargetChanges = {}
        provided = data.model_fields_set
        if "peer_id" in provided and data.peer_id is not None and data.peer_id != target.peer_id:
            peer = self._peer(parent, data.peer_id)
            changes["peer_id"] = data.peer_id
            changes["hostname"] = str(peer.get("hostname") or "")
            dns_name = peer.get("dns_name")
            changes["dns_name"] = dns_name if isinstance(dns_name, str) else None
        if "hostname" in provided and data.hostname is not None:
            changes["hostname"] = data.hostname
        if "dns_name" in provided:
            changes["dns_name"] = data.dns_name
        if "service_type" in provided and data.service_type is not None:
            changes["service_type"] = data.service_type
        if "port" in provided and data.port is not None:
            changes["port"] = data.port
        if "path_prefix" in provided:
            changes["path_prefix"] = data.path_prefix
        if "allowed_actions" in provided and data.allowed_actions is not None:
            changes["allowed_actions"] = list(dict.fromkeys(data.allowed_actions))
        if "label" in provided and data.label is not None:
            changes["label"] = data.label
        problem = target_shape_problem(
            service_type=changes.get("service_type", target.service_type),
            allowed_actions=list(changes.get("allowed_actions", target.allowed_actions)),
            path_prefix=changes.get("path_prefix", target.path_prefix),
        )
        if problem is not None:
            raise refused_field("allowed_actions", problem)
        if changes:
            target = await network_target_repo.update(self.db, target=target, changes=changes)
            await self._audit(ctx, target, "updated", {"fields": sorted(changes)})
        return await self._read(ctx, target, parent)

    async def delete(
        self, ctx: AuthContext, *, target_id: UUID, connection_id: UUID | None = None
    ) -> None:
        target, _parent = await self._manageable(ctx, target_id, connection_id)
        await resource_grant_repo.delete_for_resource(
            self.db,
            organization_id=ctx.organization_id,
            resource_type=NETWORK_TARGET.key,
            resource_id=target.id,
        )
        await network_target_repo.delete(self.db, target=target)
        await self._audit(ctx, target, "deleted", {"service_type": target.service_type})

    async def _audit(
        self, ctx: AuthContext, target: NetworkTarget, action: str, details: dict[str, object]
    ) -> None:
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action=f"network_target.{action}",
            target_type=NETWORK_TARGET.key,
            target_id=str(target.id),
            details={"connection_id": str(target.connection_id), **details},
        )


class NetworkSharingGuard:
    """Sharing rules for connections and targets, beyond the generic layer.

    Only `use` and `edit` may be granted, visibility is private or org, and
    a personal connection - or a target somehow under one - is never shared.
    The loaders refuse those rows first; this is the same rule where the
    grant would be written, so no other caller of the sharing service can
    widen past it.
    """

    async def before_visibility(
        self, db: AsyncSession, ctx: AuthContext, resource: OwnedResource, visibility: Visibility
    ) -> None:
        if visibility is Visibility.TEAM:
            raise BadRequestError(message="Network resources are private or organization-wide")
        await self._require_org_scope(db, resource)

    async def before_share(
        self, db: AsyncSession, ctx: AuthContext, resource: OwnedResource, change: ShareChange
    ) -> Deferred | None:
        if change.level is not None and change.level not in (GrantLevel.USE, GrantLevel.EDIT):
            raise refused_field("level", "Network resources are shared at use or edit")
        if change.visibility is Visibility.TEAM:
            raise BadRequestError(message="Network resources are private or organization-wide")
        await self._require_org_scope(db, resource)
        return None

    async def adopt(self, db: AsyncSession, ctx: AuthContext, resource: OwnedResource) -> None:
        resource.owner_user_id = ctx.subject_id

    @staticmethod
    async def _require_org_scope(db: AsyncSession, resource: OwnedResource) -> None:
        if isinstance(resource, NetworkConnection):
            if resource.scope != "org":
                raise BadRequestError(message="A personal network connection cannot be shared")
            return
        assert isinstance(resource, NetworkTarget)
        parent = await network_connection_repo.get_by_id(
            db, organization_id=resource.organization_id, connection_id=resource.connection_id
        )
        if parent is None or parent.scope != "org":
            raise BadRequestError(message="This network target cannot be shared")


register_sharing_guard(NETWORK_CONNECTION, NetworkSharingGuard())
register_sharing_guard(NETWORK_TARGET, NetworkSharingGuard())
