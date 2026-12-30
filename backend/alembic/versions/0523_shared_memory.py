"""Shared Memory Phase 0: spaces, types, records, files, grants, changes.

Additive only. Knowledge bases, memory claims, context and Virtual Tables
are untouched; a promoted claim links through ``memory_records.claim_id``.
A personal space is org-bound (one per user per organization), a workspace
space is one per organization, and agents/external clients are grantees in
``memory_grants`` - never owners. ``ResourceGrant`` cannot express agent or
external subjects, a propose-only level, or cross-org subjects, which is
why this table exists instead of widening that one.

Revision ID: 0523_shared_memory
Revises: 0522_merge_t3_v11350
Create Date: 2026-12-31
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0523_shared_memory"
down_revision: str = "0522_merge_t3_v11350"
branch_labels: None = None
depends_on: None = None

_ACTOR_KINDS = "'user', 'agent', 'external'"
_RECORD_STATUSES = "'current', 'superseded', 'retracted', 'proposed', 'conflict', 'rejected'"


def _actor_columns() -> list[sa.Column]:
    return [
        sa.Column("author_kind", sa.String(16), nullable=False),
        sa.Column(
            "author_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "author_agent_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("agents.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("external_client_id", sa.String(128), nullable=True),
    ]


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "memory_spaces",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("owner_kind", sa.String(8), nullable=False),
        sa.Column(
            "owner_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("visibility", sa.String(16), nullable=False),
        sa.Column("retention_days", sa.Integer(), server_default="30", nullable=False),
        sa.Column("next_cursor", sa.BigInteger(), server_default="0", nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("organization_id", "id", name="uq_memory_space_org_id"),
        sa.CheckConstraint("owner_kind IN ('user', 'org')", name="owner_kind"),
        sa.CheckConstraint(
            "(owner_kind = 'user') = (owner_user_id IS NOT NULL)",
            name="owner_user_matches_kind",
        ),
        sa.CheckConstraint("visibility IN ('private', 'team', 'org')", name="visibility"),
        sa.CheckConstraint("retention_days >= 1", name="retention_days"),
        sa.CheckConstraint("next_cursor >= 0", name="next_cursor"),
    )
    op.create_index("memory_spaces_organization_id_idx", "memory_spaces", ["organization_id"])
    op.create_index("memory_spaces_owner_user_id_idx", "memory_spaces", ["owner_user_id"])
    op.create_index(
        "uq_memory_space_personal",
        "memory_spaces",
        ["organization_id", "owner_user_id"],
        unique=True,
        postgresql_where=sa.text("owner_kind = 'user'"),
    )
    op.create_index(
        "uq_memory_space_workspace",
        "memory_spaces",
        ["organization_id"],
        unique=True,
        postgresql_where=sa.text("owner_kind = 'org'"),
    )

    op.create_table(
        "memory_types",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "space_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memory_spaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("base_kind", sa.String(32), nullable=False),
        sa.Column("json_schema", postgresql.JSONB(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("builtin", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        *_actor_columns(),
        *_timestamps(),
        sa.CheckConstraint(
            "base_kind IN ('event', 'metric', 'note', 'decision', 'preference', "
            "'task-state', 'handoff', 'status', 'claim', 'custom')",
            name="base_kind",
        ),
        sa.CheckConstraint("status IN ('active', 'proposed', 'archived')", name="status"),
        sa.CheckConstraint(f"author_kind IN ({_ACTOR_KINDS})", name="author_kind"),
        sa.CheckConstraint("schema_version >= 1", name="schema_version"),
    )
    op.create_index("memory_types_space_id_idx", "memory_types", ["space_id"])
    op.create_index(
        "uq_memory_type_space_name",
        "memory_types",
        ["space_id", "name"],
        unique=True,
        postgresql_where=sa.text("status <> 'archived'"),
    )

    op.create_table(
        "memory_records",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "space_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memory_spaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "type_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memory_types.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("fields", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("base_version", sa.Integer(), nullable=True),
        sa.Column(
            "supersedes_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memory_records.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("claim_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("effective_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "confirmed_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        *_actor_columns(),
        sa.Column("author_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("source_kind", sa.String(32), nullable=False),
        sa.Column("source_id", sa.String(255), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(f"status IN ({_RECORD_STATUSES})", name="status"),
        sa.CheckConstraint(f"author_kind IN ({_ACTOR_KINDS})", name="author_kind"),
        sa.CheckConstraint("version >= 1", name="version"),
        sa.CheckConstraint("schema_version >= 1", name="schema_version"),
    )
    op.create_index("memory_records_space_id_idx", "memory_records", ["space_id"])
    op.create_index("memory_records_type_id_idx", "memory_records", ["type_id"])
    op.create_index(
        "memory_records_space_status_idx",
        "memory_records",
        ["space_id", "status", "created_at"],
    )

    op.create_table(
        "memory_files",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "space_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memory_spaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("path", sa.String(512), nullable=False),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("content_text", sa.Text(), nullable=True),
        sa.Column("storage_path", sa.String(500), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("base_version", sa.Integer(), nullable=True),
        sa.Column(
            "supersedes_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memory_files.id", ondelete="SET NULL"),
            nullable=True,
        ),
        *_actor_columns(),
        *_timestamps(),
        sa.CheckConstraint(f"status IN ({_RECORD_STATUSES})", name="status"),
        sa.CheckConstraint(f"author_kind IN ({_ACTOR_KINDS})", name="author_kind"),
        sa.CheckConstraint("version >= 1", name="version"),
        sa.CheckConstraint("size >= 0", name="size"),
        sa.CheckConstraint(
            "content_text IS NOT NULL OR storage_path IS NOT NULL", name="content_present"
        ),
    )
    op.create_index("memory_files_space_id_idx", "memory_files", ["space_id"])
    op.create_index(
        "uq_memory_file_current_path",
        "memory_files",
        ["space_id", "path"],
        unique=True,
        postgresql_where=sa.text("status = 'current'"),
    )

    op.create_table(
        "memory_grants",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "space_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memory_spaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("subject_kind", sa.String(16), nullable=False),
        sa.Column(
            "subject_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "subject_group_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("groups.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "subject_agent_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("agents.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "subject_organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("external_client_id", sa.String(128), nullable=True),
        sa.Column("level", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "granted_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("proposed_by_kind", sa.String(16), nullable=True),
        sa.Column(
            "proposed_by_agent_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("agents.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("proposed_by_external_client_id", sa.String(128), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(
            "subject_kind IN ('user', 'group', 'agent', 'external', 'org')",
            name="subject_kind",
        ),
        sa.CheckConstraint("level IN ('read', 'propose', 'write', 'admin')", name="level"),
        sa.CheckConstraint("status IN ('active', 'proposed', 'revoked')", name="status"),
        sa.CheckConstraint(
            "proposed_by_kind IS NULL OR proposed_by_kind IN ('user', 'agent', 'external')",
            name="proposed_by_kind",
        ),
    )
    op.create_index("memory_grants_space_id_idx", "memory_grants", ["space_id"])

    op.create_table(
        "memory_changes",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "space_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memory_spaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("cursor", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(48), nullable=False),
        sa.Column(
            "record_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memory_records.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "file_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memory_files.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "type_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memory_types.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "grant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memory_grants.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("actor_kind", sa.String(16), nullable=False),
        sa.Column(
            "actor_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "actor_agent_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("agents.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("external_client_id", sa.String(128), nullable=True),
        sa.Column("summary", sa.String(500), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.UniqueConstraint("space_id", "cursor", name="uq_memory_change_space_cursor"),
        sa.CheckConstraint("cursor >= 1", name="cursor"),
        sa.CheckConstraint(f"actor_kind IN ({_ACTOR_KINDS})", name="actor_kind"),
    )
    op.create_index("memory_changes_space_cursor_idx", "memory_changes", ["space_id", "cursor"])


def downgrade() -> None:
    op.drop_table("memory_changes")
    op.drop_table("memory_grants")
    op.drop_table("memory_files")
    op.drop_table("memory_records")
    op.drop_table("memory_types")
    op.drop_table("memory_spaces")
