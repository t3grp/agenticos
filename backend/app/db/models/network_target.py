"""A named service on one device of an organization network connection (#485).

A target is the unit an organization shares: an administrator picks a device
(peer) from an organization connection's snapshot, names one service on it,
and grants members or groups `use` or `edit` on this row through the generic
resource-grant table. There is no role subject in that table - a whole role
reaches a target only through its permission scopes, which is why the default
visibility is `private`: org visibility combined with a `shared` scope would
reach every holder of that scope without any grant naming them.

`peer_id` is the identity. `hostname` and `dns_name` are a display snapshot
taken from the connection's peer list when the target is written; nothing may
resolve a destination from them - admission rechecks `peer_id` against the
parent connection's live snapshot.
"""

import uuid

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class NetworkTarget(Base, TimestampMixin):
    """One shareable service endpoint on a peer of an org connection."""

    __tablename__ = "network_targets"
    __table_args__ = (
        # The composite foreign key pins the target to a connection in its own
        # organization, so a missed tenant filter is a constraint violation
        # rather than a cross-tenant row. Deleting the connection deletes its
        # targets; grants on them are the service's to remove, as everywhere.
        ForeignKeyConstraint(
            ["connection_id", "organization_id"],
            ["network_connections.id", "network_connections.organization_id"],
            name="fk_network_target_connection_org",
            ondelete="CASCADE",
        ),
        CheckConstraint("visibility IN ('private', 'org')", name="ck_network_target_visibility"),
        CheckConstraint(
            "service_type IN ('http', 'https', 'mcp', 'ssh', 'sftp', 'smb', 'tcp')",
            name="ck_network_target_service_type",
        ),
        CheckConstraint("port BETWEEN 1 AND 65535", name="ck_network_target_port"),
        CheckConstraint(
            "path_prefix IS NULL OR (path_prefix LIKE '/%' AND position('..' in path_prefix) = 0)",
            name="ck_network_target_path_prefix",
        ),
        CheckConstraint(
            "jsonb_typeof(allowed_actions) = 'array'",
            name="ck_network_target_allowed_actions",
        ),
        UniqueConstraint("id", "organization_id", name="uq_network_target_id_org"),
        Index(
            "ix_network_target_org_connection_created",
            "organization_id",
            "connection_id",
            "created_at",
        ),
        Index("ix_network_target_connection", "connection_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # The creator. SET NULL preserves the organization's target when they go;
    # an unowned private target is still reachable by whoever manages the
    # parent connection, and sharing it private again adopts it.
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    visibility: Mapped[str] = mapped_column(
        String(16), nullable=False, default="private", server_default=text("'private'")
    )
    peer_id: Mapped[str] = mapped_column(String(128), nullable=False)
    hostname: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    dns_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    service_type: Mapped[str] = mapped_column(String(16), nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    path_prefix: Mapped[str | None] = mapped_column(String(512), nullable=True)
    allowed_actions: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: ["probe"],
        server_default=text("'[\"probe\"]'::jsonb"),
    )
    label: Mapped[str] = mapped_column(String(120), nullable=False)

    def __repr__(self) -> str:
        return (
            f"<NetworkTarget(id={self.id}, service_type={self.service_type}, "
            f"port={self.port}, label={self.label!r})>"
        )
