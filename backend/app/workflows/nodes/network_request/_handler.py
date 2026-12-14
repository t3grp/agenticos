"""`network.request`: one request to a shared network target (#485 slice 4).

The config pins a target id - never a host, port or URL - and the path,
method and body arrive as inputs. Publishing checks the graph's author may
use that target (`networks:use` on it and its connection, the `request`
action, an HTTP/HTTPS/MCP service, the organization switch on); a run
re-admits its own principal through the same service the API calls, so a
target unshared between publishing and running refuses at run time.

The answer is the status, headers and body text, truncated at the
configured cap with `truncated` saying so. A non-2xx status is an answer,
not a failure - the far side is an internal service whose error body is
often the useful part. A `POST` may have acted even when no answer came
back, so it is `at_least_once` and an uncertain outcome stops for a
person; a `GET` is idempotent.
"""

import json
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.permissions import AuthContext
from app.services.network_connections.authority import (
    authorize_target_use,
    tailscale_enabled_for_org,
)
from app.services.network_connections.http_target import (
    HTTP_SERVICE_TYPES,
    MAX_RESPONSE_BYTES,
    NetworkTargetUnavailable,
    headers_problem,
    request_target,
)
from app.services.workflow_execution import context
from app.workflows.contracts.definition import RetryGuarantee
from app.workflows.contracts.results import Completed, Failed, NodeResult, Uncertain, WorkflowError


class NetworkRequestConfig(BaseModel):
    """Which shared target this step calls, and how much answer it takes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    target_id: UUID = Field(
        json_schema_extra={"x-resource": "network_target"},
        description="The shared network target this step calls, pinned when published.",
    )
    max_response_bytes: int = Field(
        default=256_000,
        ge=1,
        le=MAX_RESPONSE_BYTES,
        description="The most response body this step takes; more is truncated.",
    )


class NetworkRequestInput(BaseModel):
    """The request itself, bound from earlier steps."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    method: Literal["GET", "POST"] = "GET"
    path: str = Field(
        default="/",
        min_length=1,
        max_length=4096,
        description="A path inside the target's pinned prefix, query included.",
    )
    headers: dict[str, str] = Field(default_factory=dict, max_length=32)
    body: Any = None


class NetworkRequestOutput(BaseModel):
    """What the pinned service answered."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: int
    headers: dict[str, list[str]]
    body: str
    truncated: bool = False


async def available_for_organization(db: AsyncSession, organization_id: UUID) -> bool:
    """New use only where the organization turned Tailscale on (#485)."""
    return await tailscale_enabled_for_org(db, organization_id)


async def check_resources(
    db: AsyncSession, ctx: AuthContext, config: BaseModel
) -> list[tuple[str, str]]:
    """Refuse publishing a step whose author may not use its target."""
    if not isinstance(config, NetworkRequestConfig):
        return []
    try:
        admitted = await authorize_target_use(db, ctx, config.target_id, "request")
    except AppException:
        return [("target_id", "This network target is not available to you")]
    if admitted.target.service_type not in HTTP_SERVICE_TYPES:
        return [("target_id", "This step needs an HTTP, HTTPS or MCP target")]
    return []


def retry_guarantee_for(config: BaseModel | None) -> RetryGuarantee:
    """The method is an input, so a call's guarantee is the kind's own."""
    return "at_least_once"


def _failed(code: str, message: str, *, retryable: bool = False) -> Failed:
    return Failed(error=WorkflowError(code=code, message=message, retryable=retryable))


async def handle(config: BaseModel | None, node_input: BaseModel | None) -> NodeResult:
    """Send the bound request as the run's principal, re-admitted fresh."""
    if not isinstance(config, NetworkRequestConfig) or not isinstance(
        node_input, NetworkRequestInput
    ):
        return _failed("NETWORK_STEP_NOT_CONFIGURED", "This step needs a network target")
    problem = headers_problem(node_input.headers)
    if problem is not None:
        return _failed("NETWORK_REQUEST_REFUSED", problem)
    body = b""
    headers = dict(node_input.headers)
    if node_input.body is not None:
        if node_input.method == "GET":
            return _failed("NETWORK_REQUEST_REFUSED", "A GET request has no body")
        body = (
            node_input.body.encode()
            if isinstance(node_input.body, str)
            else json.dumps(node_input.body, ensure_ascii=False).encode()
        )
        headers.setdefault("Content-Type", "application/json")
    try:
        response = await request_target(
            context.current().auth,
            config.target_id,
            method=node_input.method,
            path=node_input.path,
            headers=headers,
            body=body,
            max_bytes=config.max_response_bytes,
        )
    except NetworkTargetUnavailable:
        if node_input.method == "POST":
            return Uncertain(detail="The request may have reached the target; no answer came back")
        return _failed(
            "NETWORK_TARGET_UNAVAILABLE",
            "This network target is not available",
            retryable=True,
        )
    except AppException as exc:
        return _failed("NETWORK_REQUEST_REFUSED", exc.message)
    return Completed[NetworkRequestOutput](
        output=NetworkRequestOutput(
            status=response.status,
            headers=response.headers,
            body=response.body.decode("utf-8", errors="replace"),
            truncated=response.truncated,
        )
    )
