"""Calling shared network targets an agent is bound to (#485 slice 4)."""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.tools import AgentDepsT
from pydantic_ai.toolsets import AbstractToolset

from app.agents.capabilities.network_targets._toolset import build_network_targets_toolset

MAX_TARGETS = 20

# Where the runner hands a run whether its organization turned Tailscale on.
# A builder cannot ask the database, and an agent in an organization that
# never opted in must not be offered a tool that can only refuse.
NETWORK_TARGETS_ENABLED_RESOURCE = "network_targets_enabled"


class NetworkTargetsConfig(BaseModel):
    """Which shared targets this agent may call."""

    model_config = ConfigDict(extra="forbid")

    target_ids: list[UUID] = Field(
        default_factory=list,
        max_length=MAX_TARGETS,
        json_schema_extra={"x-resource": "network_target"},
        title="Network targets it may call",
        description=(
            "Shared HTTP, HTTPS or MCP services on the organization's private "
            "network. The agent can call only these, and only while the person "
            "it runs for may use them."
        ),
    )

    @field_validator("target_ids")
    @classmethod
    def _each_once(cls, target_ids: list[UUID]) -> list[UUID]:
        if len(set(target_ids)) != len(target_ids):
            raise ValueError("A network target is named once")
        return target_ids


@dataclass
class NetworkTargets(AbstractCapability[AgentDepsT]):
    """Lets an agent call the network targets its binding names.

    Which targets is the binding's configuration - part of the published
    spec, which the model cannot rewrite. A call naming any other target is
    refused before anything opens, and every call re-admits the member the
    run acts for against the target and its connection.
    """

    target_ids: tuple[UUID, ...] = ()

    _toolset: AbstractToolset[Any] | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def get_toolset(self) -> AbstractToolset[Any]:
        """The network target toolset, built once per capability instance."""
        if self._toolset is None:
            self._toolset = build_network_targets_toolset(target_ids=self.target_ids)
        return self._toolset
