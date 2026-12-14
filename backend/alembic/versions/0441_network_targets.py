"""Shared network targets on organization connections (#485).

`network_targets` names one service on one peer of an organization
Tailscale connection, so an administrator can share that service - and only
that service - with a member or a group through the generic resource-grant
table at `use` or `edit`. The composite foreign key to
`network_connections(id, organization_id)` keeps a target in its parent's
organization by construction, and deleting the connection deletes its
targets. Visibility defaults to private: org visibility under a `shared`
permission scope would reach its holders without any grant naming them.

Revision ID: 0441_network_targets
Revises: 0440_org_tailscale
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0441_network_targets"
down_revision: str | Sequence[str] | None = "0440_org_tailscale"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "network_targets",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("connection_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "visibility", sa.String(length=16), server_default=sa.text("'private'"), nullable=False
        ),
        sa.Column("peer_id", sa.String(length=128), nullable=False),
        sa.Column("hostname", sa.String(length=255), nullable=False),
        sa.Column("dns_name", sa.String(length=255), nullable=True),
        sa.Column("service_type", sa.String(length=16), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("path_prefix", sa.String(length=512), nullable=True),
        sa.Column(
            "allowed_actions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[\"probe\"]'::jsonb"),
            nullable=False,
        ),
        sa.Column("label", sa.String(length=120), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "jsonb_typeof(allowed_actions) = 'array'",
            name="network_targets_ck_network_target_allowed_actions_check",
        ),
        sa.CheckConstraint(
            "path_prefix IS NULL OR (path_prefix LIKE '/%' AND position('..' in path_prefix) = 0)",
            name="network_targets_ck_network_target_path_prefix_check",
        ),
        sa.CheckConstraint(
            "port BETWEEN 1 AND 65535", name="network_targets_ck_network_target_port_check"
        ),
        sa.CheckConstraint(
            "service_type IN ('http', 'https', 'mcp', 'ssh', 'sftp', 'smb', 'tcp')",
            name="network_targets_ck_network_target_service_type_check",
        ),
        sa.CheckConstraint(
            "visibility IN ('private', 'org')",
            name="network_targets_ck_network_target_visibility_check",
        ),
        sa.ForeignKeyConstraint(
            ["connection_id", "organization_id"],
            ["network_connections.id", "network_connections.organization_id"],
            name="fk_network_target_connection_org",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="network_targets_organization_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_user_id"],
            ["users.id"],
            name="network_targets_owner_user_id_fkey",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="network_targets_pkey"),
        sa.UniqueConstraint("id", "organization_id", name="uq_network_target_id_org"),
    )
    op.create_index(
        "ix_network_target_connection", "network_targets", ["connection_id"], unique=False
    )
    op.create_index(
        "ix_network_target_org_connection_created",
        "network_targets",
        ["organization_id", "connection_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "network_targets_organization_id_idx",
        "network_targets",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "network_targets_owner_user_id_idx",
        "network_targets",
        ["owner_user_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("network_targets_owner_user_id_idx", table_name="network_targets")
    op.drop_index("network_targets_organization_id_idx", table_name="network_targets")
    op.drop_index("ix_network_target_org_connection_created", table_name="network_targets")
    op.drop_index("ix_network_target_connection", table_name="network_targets")
    op.drop_table("network_targets")
