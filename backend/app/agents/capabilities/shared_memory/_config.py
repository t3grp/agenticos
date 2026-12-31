"""How a bound Shared Memory capability is configured: one level per space."""

from typing import Any, Literal

from pydantic import BaseModel, Field

BindingLevel = Literal["off", "read", "write", "write+propose-share"]
"""What one binding allows. `write+propose-share` adds proposing a share;
the owner still approves it, and no binding grants access directly."""

_LEVEL_LABELS: dict[str, Any] = {
    "off": "Off - this agent cannot reach the space",
    "read": "Read - catalog, updates, records and files",
    "write": "Write - read, plus records and files (personal writes are proposed)",
    "write+propose-share": "Write and propose sharing - the owner approves each share",
}


class SharedMemoryConfig(BaseModel):
    """Per-agent Shared Memory bindings: the workspace space, the personal space.

    A binding names a space kind, never a space id: the workspace is the
    run organization's, the personal space is the audience user's own, and
    only when that user is the only listener. The level is a ceiling - the
    run audience's rights narrow it further, never the publisher's widen it.
    """

    workspace_level: BindingLevel = Field(
        title="Workspace memory",
        default="read",
        description=(
            "What this agent may do in the organization's shared workspace memory: "
            "typed records, files and the change feed every bound agent shares. "
            "Writes land directly and carry the agent, run and conversation as "
            "provenance. An anonymous run reaches it only through an explicit "
            "grant to this agent."
        ),
        json_schema_extra={"x-enum-labels": _LEVEL_LABELS},
    )
    personal_level: BindingLevel = Field(
        title="Personal memory",
        default="off",
        description=(
            "What this agent may do in the personal memory of the person it is "
            "alone with. Off by default. It is never reached in a group chat or "
            "a shared conversation, and writes are proposed for the owner to "
            "approve rather than landing directly."
        ),
        json_schema_extra={"x-enum-labels": _LEVEL_LABELS},
    )
