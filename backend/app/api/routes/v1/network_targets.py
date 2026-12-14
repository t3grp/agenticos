"""Shared network targets on organization connections (#485).

Collection routes carry the permission gate; per-target routes do not, so a
member holding only a grant on one target is resolved by the service against
that row rather than refused by their role. Sharing itself is the generic
router mounted beside these.
"""

import base64
import binascii
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import Auth, NetworkTargetSvc, no_store_response, require
from app.core.exceptions import BadRequestError
from app.core.permissions import Perm
from app.schemas.network_target import (
    NetworkTargetCreate,
    NetworkTargetList,
    NetworkTargetProbeRead,
    NetworkTargetRead,
    NetworkTargetRequestCreate,
    NetworkTargetRequestRead,
    NetworkTargetUpdate,
)
from app.services.network_connections.http_target import probe_target, request_target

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


@router.post("/{target_id}/probe", response_model=NetworkTargetProbeRead)
async def probe_shared_target(target_id: UUID, ctx: Auth) -> Any:
    """Is the pinned HTTP/HTTPS/MCP service answering? Any status counts.

    Admission is the service's, rechecked before anything opens: the
    organization switch, `networks:use` on the target and its connection,
    the `probe` action, and the device still on the connection. A refusal
    is one generic sentence; an unreachable service answers `reachable:
    false` rather than erroring.
    """
    result = await probe_target(ctx, target_id)
    return NetworkTargetProbeRead(
        reachable=result.reachable, status=result.status, truncated=result.truncated
    )


@router.post("/{target_id}/request", response_model=NetworkTargetRequestRead)
async def request_shared_target(
    target_id: UUID, data: NetworkTargetRequestCreate, ctx: Auth
) -> Any:
    """One bounded GET/POST inside the target's pinned path prefix.

    HTTP, HTTPS and MCP targets only - an MCP target takes POST, so a
    JSON-RPC call passes through the same pinned client. The destination
    is the registered peer, scheme and port; the path may not leave the
    prefix, redirects are returned rather than followed, and the answer
    is capped at `max_bytes` with `truncated` saying so.
    """
    if data.body_b64 is not None:
        try:
            body = base64.b64decode(data.body_b64, validate=True)
        except binascii.Error:
            raise BadRequestError(message="body_b64 is not valid base64") from None
    else:
        body = (data.body or "").encode()
    response = await request_target(
        ctx,
        target_id,
        method=data.method,
        path=data.path,
        headers=data.headers,
        body=body,
        max_bytes=data.max_bytes,
    )
    return NetworkTargetRequestRead(
        status=response.status,
        headers=response.headers,
        body=response.body.decode("utf-8", errors="replace"),
        body_b64=base64.b64encode(response.body).decode(),
        truncated=response.truncated,
    )
