"""Network targets capability - call shared internal services (#485)."""

from app.agents.capabilities._registry import (
    CapabilityBuildContext,
    CapabilityToolInfo,
    register,
)
from app.agents.capabilities.network_targets._capability import (
    NETWORK_TARGETS_ENABLED_RESOURCE,
    NetworkTargets,
    NetworkTargetsConfig,
)

__all__ = [
    "NETWORK_TARGETS_ENABLED_RESOURCE",
    "NetworkTargets",
    "NetworkTargetsConfig",
]


@register(
    id="network_targets",
    name="Network targets",
    category="network",
    description=(
        "Call shared HTTP, HTTPS or MCP services on the organization's "
        "private network, pinned to the targets an administrator shared."
    ),
    tools=(
        CapabilityToolInfo(
            id="network_request",
            description="Call a shared internal service this agent is bound to.",
            side_effecting=True,
            read_only=False,
            always_requires_approval=True,
        ),
    ),
    config_schema=NetworkTargetsConfig,
    side_effecting=True,
    scopes=("networks:use",),
)
def _build(ctx: CapabilityBuildContext) -> NetworkTargets | None:
    """Build the capability, or nothing when it could only refuse.

    No bound target, or an organization that never turned Tailscale on,
    means no tool at all: advertising one that always refuses is worse
    than none, because the model keeps trying it.
    """
    config = ctx.config if isinstance(ctx.config, NetworkTargetsConfig) else NetworkTargetsConfig()
    if not config.target_ids or ctx.resources.get(NETWORK_TARGETS_ENABLED_RESOURCE) is not True:
        return None
    return NetworkTargets(target_ids=tuple(config.target_ids))
