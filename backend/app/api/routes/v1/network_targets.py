"""Shared network targets on organization connections (#485).

Collection routes carry the permission gate; per-target routes do not, so a
member holding only a grant on one target is resolved by the service against
that row rather than refused by their role. Sharing itself is the generic
router mounted beside these.
"""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import Auth, NetworkTargetSvc, no_store_response, require
from app.core.permissions import Perm
from app.schemas.network_target import (
    NetworkTargetCreate,
    NetworkTargetList,
    NetworkTargetRead,
    NetworkTargetUpdate,
)

router = APIRouter(dependencies=[Depends(no_store_response)])
connection_router = APIRouter(dependencies=[Depends(no_store_response)])


@router.get(
    "", response_model=NetworkTargetList, dependencies=[Depends(require(Perm.NETWORKS_USE))]
)
async def list_shared_targets(
    ctx: Auth,
    service: NetworkTargetSvc,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
) -> Any:
    """Targets shared with the caller, their groups, or their role scope."""
    return await service.list_shared(ctx, skip=skip, limit=limit)


@router.get("/{target_id}", response_model=NetworkTargetRead)
async def get_target(target_id: UUID, ctx: Auth, service: NetworkTargetSvc) -> Any:
    return await service.get(ctx, target_id=target_id)


@connection_router.get(
    "/{connection_id}/targets",
    response_model=NetworkTargetList,
    dependencies=[Depends(require(Perm.NETWORKS_VIEW))],
)
async def list_connection_targets(
    connection_id: UUID,
    ctx: Auth,
    service: NetworkTargetSvc,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
) -> Any:
    """One organization connection's targets, as far as the caller reaches."""
    return await service.list_by_connection(
        ctx, connection_id=connection_id, skip=skip, limit=limit
    )


@connection_router.post(
    "/{connection_id}/targets",
    response_model=NetworkTargetRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require(Perm.NETWORKS_MANAGE))],
)
async def create_connection_target(
    connection_id: UUID, data: NetworkTargetCreate, ctx: Auth, service: NetworkTargetSvc
) -> Any:
    """Name a service on a peer; private until shared, and nothing is opened."""
    return await service.create(ctx, connection_id=connection_id, data=data)


@connection_router.get("/{connection_id}/targets/{target_id}", response_model=NetworkTargetRead)
async def get_connection_target(
    connection_id: UUID, target_id: UUID, ctx: Auth, service: NetworkTargetSvc
) -> Any:
    return await service.get(ctx, target_id=target_id, connection_id=connection_id)


@connection_router.patch("/{connection_id}/targets/{target_id}", response_model=NetworkTargetRead)
async def update_connection_target(
    connection_id: UUID,
    target_id: UUID,
    data: NetworkTargetUpdate,
    ctx: Auth,
    service: NetworkTargetSvc,
) -> Any:
    return await service.update(ctx, target_id=target_id, data=data, connection_id=connection_id)


@connection_router.delete(
    "/{connection_id}/targets/{target_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
)
async def delete_connection_target(
    connection_id: UUID, target_id: UUID, ctx: Auth, service: NetworkTargetSvc
) -> None:
    await service.delete(ctx, target_id=target_id, connection_id=connection_id)
