"""How a bound Computer Workspace capability is configured: one level."""

from typing import Any, Literal

from pydantic import BaseModel, Field

BindingLevel = Literal["off", "read", "write"]
"""What one binding allows in the thread's workspace. Exec needs `write`
and a person's approval on every call, whatever the level."""

_LEVEL_LABELS: dict[str, Any] = {
    "off": "Off - this agent cannot reach a workspace",
    "read": "Read - list and read workspace files",
    "write": "Write - read, plus files and approved code execution",
}


class ComputerWorkspaceConfig(BaseModel):
    """Per-agent Computer Workspace binding.

    The binding names a level, never a workspace: the workspace is the run
    organization's, keyed by the conversation thread, and only exists at
    all when the operator has enabled the pilot for that organization.
    """

    level: BindingLevel = Field(
        title="Computer workspace",
        default="off",
        description=(
            "What this agent may do in its thread's computer workspace on "
            "Cloudflare: a persistent working directory where files survive "
            "between runs and small JavaScript modules run against them. "
            "Off by default, and only for organizations the operator has "
            "enabled. Running code always needs a person's approval, the "
            "workspace holds no credentials or logins, and network egress "
            "is denied unless the operator allows a host."
        ),
        json_schema_extra={"x-enum-labels": _LEVEL_LABELS},
    )
