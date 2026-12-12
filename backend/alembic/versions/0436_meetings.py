"""Meetings: calendar detection opt-in and detected occurrences (issue #457).

`organizations.meetings_enabled` is the organization's switch, off by
default; `meeting_syncs` is one person's opt-in per connected calendar
account; `meetings` holds the occurrences a sync read, unique per
(connection, provider event id, start) so re-reading a window upserts
instead of duplicating. Detection only - nothing joins or records.

Revision ID: 0436_meetings
Revises: 0435_react_artifact_versions
Create Date: 2026-12-13
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0436_meetings"
down_revision: str = "0435_react_artifact_versions"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column(
            "meetings_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.create_table(
        "meeting_syncs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("connection_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "is_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "consecutive_failures",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "consecutive_failures >= 0", name="ck_meeting_syncs_consecutive_failures"
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"], ["mcp_connections.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"], ["organizations.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id",
            "user_id",
            "connection_id",
            name="uq_meeting_syncs_org_user_connection",
        ),
    )
    op.create_index(
        "ix_meeting_syncs_connection_id", "meeting_syncs", ["connection_id"], unique=False
    )
    op.create_index(
        "ix_meeting_syncs_organization_id",
        "meeting_syncs",
        ["organization_id"],
        unique=False,
    )
    op.create_index("ix_meeting_syncs_user_id", "meeting_syncs", ["user_id"], unique=False)
    op.create_table(
        "meetings",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("connection_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("external_id", sa.String(length=512), nullable=False),
        sa.Column("subject", sa.String(length=1024), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("organizer", sa.String(length=512), nullable=False),
        sa.Column(
            "attendees",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("join_url", sa.String(length=2048), nullable=False),
        sa.Column("join_provider", sa.String(length=16), nullable=True),
        sa.Column("location", sa.String(length=1024), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'scheduled'"),
        ),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "join_provider IS NULL OR join_provider IN ('zoom', 'meet', 'teams', 'other')",
            name="ck_meetings_join_provider",
        ),
        sa.CheckConstraint(
            "provider IN ('google_calendar', 'outlook_calendar')",
            name="ck_meetings_provider",
        ),
        sa.CheckConstraint(
            "status IN ('scheduled', 'cancelled')", name="ck_meetings_status"
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"], ["mcp_connections.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"], ["organizations.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "connection_id",
            "external_id",
            "starts_at",
            name="uq_meetings_connection_event_start",
        ),
    )
    op.create_index(
        "ix_meetings_connection_id", "meetings", ["connection_id"], unique=False
    )
    op.create_index(
        "ix_meetings_org_user_starts",
        "meetings",
        ["organization_id", "user_id", "starts_at"],
        unique=False,
    )
    op.create_index(
        "ix_meetings_organization_id", "meetings", ["organization_id"], unique=False
    )
    op.create_index("ix_meetings_user_id", "meetings", ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_meetings_user_id", table_name="meetings")
    op.drop_index("ix_meetings_organization_id", table_name="meetings")
    op.drop_index("ix_meetings_org_user_starts", table_name="meetings")
    op.drop_index("ix_meetings_connection_id", table_name="meetings")
    op.drop_table("meetings")
    op.drop_index("ix_meeting_syncs_user_id", table_name="meeting_syncs")
    op.drop_index("ix_meeting_syncs_organization_id", table_name="meeting_syncs")
    op.drop_index("ix_meeting_syncs_connection_id", table_name="meeting_syncs")
    op.drop_table("meeting_syncs")
    op.drop_column("organizations", "meetings_enabled")
