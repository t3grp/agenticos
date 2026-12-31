"""Shared Memory Phase 1: write provenance and one live grant per subject.

Files and change-feed rows gain the run/conversation provenance records
already carried, so every agent write names its agent, run and
conversation. A partial unique index makes one live-or-proposed grant
per subject per space a database fact, not only a service check; the
service revokes an expired grant before re-granting, because expiry
cannot be an index predicate.

Revision ID: 0524_shared_memory_phase1
Revises: 0523_shared_memory
Create Date: 2026-12-31
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0524_shared_memory_phase1"
down_revision: str = "0523_shared_memory"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.add_column(
        "memory_files",
        sa.Column("author_run_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "memory_files",
        sa.Column("source_kind", sa.String(32), server_default="api", nullable=False),
    )
    op.add_column("memory_files", sa.Column("source_id", sa.String(255), nullable=True))
    op.add_column(
        "memory_changes",
        sa.Column("actor_run_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "memory_changes",
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_index(
        "uq_memory_grant_live_subject",
        "memory_grants",
        [
            "space_id",
            "subject_kind",
            sa.text("coalesce(subject_user_id::text, '')"),
            sa.text("coalesce(subject_group_id::text, '')"),
            sa.text("coalesce(subject_agent_id::text, '')"),
            sa.text("coalesce(subject_organization_id::text, '')"),
            sa.text("coalesce(external_client_id, '')"),
        ],
        unique=True,
        postgresql_where=sa.text("status IN ('active', 'proposed')"),
    )


def downgrade() -> None:
    op.drop_index("uq_memory_grant_live_subject", table_name="memory_grants")
    op.drop_column("memory_changes", "conversation_id")
    op.drop_column("memory_changes", "actor_run_id")
    op.drop_column("memory_files", "source_id")
    op.drop_column("memory_files", "source_kind")
    op.drop_column("memory_files", "author_run_id")
