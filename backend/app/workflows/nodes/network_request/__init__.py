"""`network.request` - registration and nothing else. See `_handler.py` and `README.md`."""

from app.workflows._registry import register
from app.workflows.contracts.definition import NodeDefinition, Port
from app.workflows.nodes.network_request._handler import (
    NetworkRequestConfig,
    NetworkRequestInput,
    NetworkRequestOutput,
    available_for_organization,
    check_resources,
    handle,
    retry_guarantee_for,
)

__all__ = ["NetworkRequestConfig", "NetworkRequestInput", "NetworkRequestOutput"]

register(
    NodeDefinition(
        id="network.request",
        version=1,
        name="Network target request",
        category="network",
        description=(
            "Call a shared HTTP, HTTPS or MCP service on the organization's "
            "private network, pinned to the target an administrator shared."
        ),
        kind="action",
        config_schema=NetworkRequestConfig,
        input_schema=NetworkRequestInput,
        output_schema=NetworkRequestOutput,
        ports=(
            Port(id="in", label="In", kind="input", schema=None),
            Port(id="out", label="Out", kind="output", schema=NetworkRequestOutput),
        ),
        effect_kind="write",
        retry_guarantee="at_least_once",
        scopes=frozenset({"networks:use"}),
        handler=handle,
        resource_check=check_resources,
        available_for_organization=available_for_organization,
        retry_guarantee_for=retry_guarantee_for,
    )
)
