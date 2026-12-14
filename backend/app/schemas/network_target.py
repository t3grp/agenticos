"""Network target request and response schemas (#485).

The action vocabulary is closed and per service: a target may only ever allow
the actions its service type understands, so an `exec` can never be attached
to an HTTP endpoint by a later edit, and admission checks membership in this
list rather than interpreting free text.
"""

from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.schemas.base import BaseSchema, TimestampSchema

NetworkServiceType = Literal["http", "https", "mcp", "ssh", "sftp", "smb", "tcp"]
NetworkTargetAction = Literal["probe", "open", "request", "read", "write", "exec"]
NetworkTargetVisibility = Literal["private", "org"]

ALLOWED_ACTIONS_BY_SERVICE: dict[str, tuple[NetworkTargetAction, ...]] = {
    "http": ("probe", "open", "request", "read", "write"),
    "https": ("probe", "open", "request", "read", "write"),
    "mcp": ("probe", "open", "request", "read", "write"),
    "ssh": ("probe", "open", "exec"),
    "sftp": ("probe", "open", "read", "write"),
    "smb": ("probe", "open", "read", "write"),
    "tcp": ("probe", "open"),
}
"""Which actions each service type may allow; `probe` is the safe default."""

_PATH_PREFIX_SERVICES = frozenset({"http", "https", "mcp", "sftp", "smb"})


def target_shape_problem(
    *,
    service_type: str,
    allowed_actions: list[str],
    path_prefix: str | None,
) -> str | None:
    """Why this combination may not be stored, or `None` when it may.

    Shared by the create schema and the service's merged update, so a partial
    edit cannot assemble a shape creation would have refused.
    """
    allowed = ALLOWED_ACTIONS_BY_SERVICE.get(service_type, ())
    if not allowed_actions:
        return "Allow at least one action"
    refused = [action for action in allowed_actions if action not in allowed]
    if refused:
        return f"A {service_type} target cannot allow: {', '.join(sorted(set(refused)))}"
    if path_prefix is not None:
        if service_type not in _PATH_PREFIX_SERVICES:
            return f"A {service_type} target has no path prefix"
        if not path_prefix.startswith("/") or ".." in path_prefix:
            return "A path prefix starts with / and contains no .."
    return None


def _dedupe(actions: list[NetworkTargetAction]) -> list[NetworkTargetAction]:
    return list(dict.fromkeys(actions))


def _probe_only() -> list[NetworkTargetAction]:
    return ["probe"]


class NetworkTargetCreate(BaseSchema):
    """Name one service on one peer of an organization connection.

    `hostname` and `dns_name` are accepted for symmetry with the read shape
    but the service snapshots both from the peer list, so what is stored is
    what the connection last observed, not what the caller typed.
    """

    peer_id: str = Field(min_length=1, max_length=128)
    hostname: str = Field(default="", max_length=255)
    dns_name: str | None = Field(default=None, max_length=255)
    service_type: NetworkServiceType
    port: int = Field(ge=1, le=65535)
    path_prefix: str | None = Field(default=None, max_length=512)
    allowed_actions: list[NetworkTargetAction] = Field(
        default_factory=_probe_only, min_length=1, max_length=6
    )
    label: str = Field(min_length=1, max_length=120)

    @model_validator(mode="after")
    def _shape(self) -> NetworkTargetCreate:
        self.allowed_actions = _dedupe(self.allowed_actions)
        problem = target_shape_problem(
            service_type=self.service_type,
            allowed_actions=list(self.allowed_actions),
            path_prefix=self.path_prefix,
        )
        if problem is not None:
            raise ValueError(problem)
        return self


class NetworkTargetUpdate(BaseSchema):
    """A partial edit; the service validates the merged shape."""

    peer_id: str | None = Field(default=None, min_length=1, max_length=128)
    hostname: str | None = Field(default=None, max_length=255)
    dns_name: str | None = Field(default=None, max_length=255)
    service_type: NetworkServiceType | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    path_prefix: str | None = Field(default=None, max_length=512)
    allowed_actions: list[NetworkTargetAction] | None = Field(
        default=None, min_length=1, max_length=6
    )
    label: str | None = Field(default=None, min_length=1, max_length=120)


class NetworkTargetRead(TimestampSchema, BaseSchema):
    """One target, with what the caller may do with it already resolved."""

    id: UUID
    organization_id: UUID
    connection_id: UUID
    owner_user_id: UUID | None
    visibility: NetworkTargetVisibility
    peer_id: str
    hostname: str
    dns_name: str | None = None
    service_type: NetworkServiceType
    port: int
    path_prefix: str | None = None
    allowed_actions: list[NetworkTargetAction]
    label: str
    can_use: bool = False
    can_manage: bool = False


class NetworkTargetList(BaseSchema):
    items: list[NetworkTargetRead]
    total: int
