"""Computer Workspace capability - a governed per-thread workspace pilot."""

from app.agents.capabilities._registry import (
    CapabilityBuildContext,
    CapabilityToolInfo,
    register,
)
from app.agents.capabilities.computer_workspace._capability import ComputerWorkspace
from app.agents.capabilities.computer_workspace._config import ComputerWorkspaceConfig

__all__ = ["COMPUTER_WORKSPACE_CAPABILITY_ID", "ComputerWorkspace", "ComputerWorkspaceConfig"]

COMPUTER_WORKSPACE_CAPABILITY_ID = "computer_workspace"


@register(
    id=COMPUTER_WORKSPACE_CAPABILITY_ID,
    name="Computer Workspace",
    category="analysis",
    description=(
        "A persistent working directory for this conversation, on Cloudflare "
        "Computer: files that survive between runs and small JavaScript "
        "modules a person approves before they run. Pilot only - off unless "
        "the operator enables it for the organization, no credentials or "
        "logins, network egress denied by default."
    ),
    tools=(
        CapabilityToolInfo(
            id="workspace_list_files",
            description="List the files in this thread's computer workspace.",
            read_only=True,
        ),
        CapabilityToolInfo(
            id="workspace_read_file",
            description="Read one file from this thread's computer workspace.",
            read_only=True,
        ),
        CapabilityToolInfo(
            id="workspace_write_file",
            description="Write one file into this thread's computer workspace.",
            side_effecting=True,
        ),
        CapabilityToolInfo(
            id="workspace_exec",
            description="Run a JavaScript module against this thread's workspace files.",
            side_effecting=True,
            always_requires_approval=True,
        ),
        CapabilityToolInfo(
            id="workspace_usage",
            description="See what this thread's computer workspace has run and stored.",
            read_only=True,
        ),
    ),
    config_schema=ComputerWorkspaceConfig,
    voice="hand_off",
)
def _build(ctx: CapabilityBuildContext) -> ComputerWorkspace | None:
    """Build the capability, or nothing when the binding is off.

    An agent bound off would advertise tools that always refuse - worse
    than not having them, because the model keeps trying. The operator's
    organization gate still applies at call time: a bound agent in an
    organization the pilot does not name gets refusals, not a workspace.
    """
    config = (
        ctx.config if isinstance(ctx.config, ComputerWorkspaceConfig) else ComputerWorkspaceConfig()
    )
    if config.level == "off":
        return None
    return ComputerWorkspace(level=config.level)
