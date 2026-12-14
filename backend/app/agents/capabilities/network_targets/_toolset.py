"""The `network_request` tool: one call to a bound shared network target.

The model chooses a bound target, a method, a path inside that target's
pinned prefix and a body. It never chooses a host, port or scheme - those
are the target an administrator registered - and the call re-admits the
member the run acts for, so a target unshared after publishing refuses.
A `POST` may change the far side, so the tool is side-effecting and every
call waits for a person's approval, whatever the binding says.
"""

import json
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field
from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from app.agents.deps import AgentDeps
from app.core.exceptions import AppException
from app.db.session import get_worker_db_context
from app.services.access import member_context
from app.services.network_connections.http_target import request_target

MAX_TOOL_RESPONSE_BYTES = 256_000


def build_network_targets_toolset(*, target_ids: tuple[UUID, ...]) -> FunctionToolset[Any]:
    """The one tool, closed over the targets the binding names."""
    bound = frozenset(target_ids)

    async def network_request(
        ctx: RunContext[AgentDeps],
        target_id: Annotated[UUID, Field(description="One of this agent's bound network targets")],
        path: Annotated[
            str,
            Field(
                description=(
                    "A path inside the target's pinned prefix, query included; never a full URL"
                )
            ),
        ] = "/",
        method: Literal["GET", "POST"] = "GET",
        body: Annotated[
            str | None,
            Field(description="The request body as text, for a POST; JSON for an MCP target"),
        ] = None,
    ) -> str:
        """Call a shared internal service this agent is bound to.

        Use this when an answer or an action lives in a service on the
        organization's private network - an internal HTTP or HTTPS API, or
        an MCP server reached by POSTing a JSON-RPC body. The target fixes
        the device, scheme, port and path prefix; name only a path inside
        that prefix. A POST may change the far side and always waits for a
        person's approval first.

        Returns:
            JSON with the response `status`, `headers`, `body` text and
            `truncated` when the body was cut at the size limit - or a
            plain sentence saying the target is not available, which is
            also the answer for a target this agent is not bound to.
        """
        deps = ctx.deps
        if (
            target_id not in bound
            or deps.organization_id is None
            or deps.run_person is None
            or deps.impersonated
        ):
            return "This network target is not available"
        async with get_worker_db_context() as db:
            auth = await member_context(
                db, organization_id=deps.organization_id, user_id=deps.run_person
            )
        if auth is None:
            return "This network target is not available"
        headers = {"Content-Type": "application/json"} if body is not None else {}
        try:
            response = await request_target(
                auth,
                target_id,
                method=method,
                path=path,
                headers=headers,
                body=(body or "").encode(),
                max_bytes=MAX_TOOL_RESPONSE_BYTES,
            )
        except AppException as exc:
            return exc.message
        return json.dumps(
            {
                "status": response.status,
                "headers": response.headers,
                "body": response.body.decode("utf-8", errors="replace"),
                "truncated": response.truncated,
            },
            ensure_ascii=False,
        )

    toolset: FunctionToolset[Any] = FunctionToolset()
    toolset.add_function(network_request, takes_ctx=True)
    return toolset
