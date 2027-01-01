"""Shared Memory capability - records, files and the change feed agents share."""

from app.agents.capabilities._registry import (
    CapabilityBuildContext,
    CapabilityToolInfo,
    register,
)
from app.agents.capabilities.shared_memory._capability import SharedMemory
from app.agents.capabilities.shared_memory._config import SharedMemoryConfig

__all__ = ["SHARED_MEMORY_CAPABILITY_ID", "SharedMemory", "SharedMemoryConfig"]

SHARED_MEMORY_CAPABILITY_ID = "shared_memory"


@register(
    id=SHARED_MEMORY_CAPABILITY_ID,
    name="Shared Memory",
    category="knowledge",
    description=(
        "Read and write the memory every bound agent shares: typed records, "
        "files and a what-changed feed, in the organization's workspace and, "
        "when bound, the personal memory of the person the agent is alone with."
    ),
    tools=(
        CapabilityToolInfo(
            id="memory_catalog",
            description="See what a shared memory space holds: its record types and files.",
            read_only=True,
        ),
        CapabilityToolInfo(
            id="memory_updates",
            description="Ask what changed in shared memory since a cursor.",
            read_only=True,
        ),
        CapabilityToolInfo(
            id="memory_query",
            description="Find current records in shared memory, by type and text.",
            read_only=True,
        ),
        CapabilityToolInfo(
            id="memory_record",
            description="Record one typed fact, decision, preference, handoff or status.",
            side_effecting=True,
        ),
        CapabilityToolInfo(
            id="memory_read_file",
            description="Read one file from shared memory by its path.",
            read_only=True,
        ),
        CapabilityToolInfo(
            id="memory_write_file",
            description="Write one file into shared memory, superseding its current version.",
            side_effecting=True,
        ),
        CapabilityToolInfo(
            id="memory_leases",
            description="See who holds which task in shared memory, and until when.",
            read_only=True,
        ),
        CapabilityToolInfo(
            id="memory_claim_task",
            description="Claim one task for this agent, under a lease that expires.",
            side_effecting=True,
        ),
        CapabilityToolInfo(
            id="memory_heartbeat",
            description="Extend this agent's lease on a task it is still working.",
            side_effecting=True,
        ),
        CapabilityToolInfo(
            id="memory_release",
            description="End this agent's lease: hand the task back, or mark it done.",
            side_effecting=True,
        ),
        CapabilityToolInfo(
            id="memory_share",
            description="Propose sharing a memory space with somebody else.",
            side_effecting=True,
            always_requires_approval=True,
        ),
    ),
    config_schema=SharedMemoryConfig,
    scopes=("memory:read", "memory:write"),
)
def _build(ctx: CapabilityBuildContext) -> SharedMemory | None:
    """Build the capability, or nothing when both bindings are off.

    An agent bound to no space would advertise tools that always refuse -
    worse than not having them, because the model keeps trying.
    """
    config = ctx.config if isinstance(ctx.config, SharedMemoryConfig) else SharedMemoryConfig()
    if config.workspace_level == "off" and config.personal_level == "off":
        return None
    return SharedMemory(
        workspace_level=config.workspace_level,
        personal_level=config.personal_level,
    )
