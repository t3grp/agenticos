"""Meetings slice 2: uploaded recordings, minutes settings (issue #457).

`meeting_recordings` is one file a person uploaded themselves, with the
consent they attested, its transcript, per-chunk resume text, the minutes
agent's answer and where the Minutes record landed. The organization gains
where minutes go (`meeting_minutes_table_id` plus a column-id mapping - no
seeded Minutes table, its columns are the organization's own) and how long
recording audio is kept. `ck_agent_kind` widens for the minutes system
agent. Nothing here joins or records a meeting.

Revision ID: 0437_meeting_recordings
Revises: 0436_meetings
Create Date: 2026-12-13
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0437_meeting_recordings"
down_revision: str = "0436_meetings"
branch_labels: None = None
depends_on: None = None

_KINDS = (
    "kind IN ('agent', 'judge', 'drafter', 'generator', 'classifier',"
    " 'improver', 'extractor', 'coverage', 'minutes')"
)
_KINDS_BEFORE = (
    "kind IN ('agent', 'judge', 'drafter', 'generator', 'classifier',"
    " 'improver', 'extractor', 'coverage')"
)


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column("meeting_minutes_table_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_organizations_meeting_minutes_table",
        "organizations",
        "virtual_tables",
        ["meeting_minutes_table_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column(
        "organizations",
        sa.Column(
            "meeting_minutes_columns",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column(
        "organizations",
        sa.Column(
            "meeting_recording_retention_days",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("30"),
        ),
    )
    op.create_check_constraint(
        "ck_organization_meeting_recording_retention",
        "organizations",
        "meeting_recording_retention_days >= 0",
    )
    op.create_table(
        "meeting_recordings",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("meeting_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("filename", sa.String(length=512), nullable=False),
        sa.Column("mime_type", sa.String(length=128), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("storage_path", sa.String(length=1024), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "status", sa.String(length=16), nullable=False, server_default=sa.text("'uploaded'")
        ),
        sa.Column("consent_attested_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("consent_attested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consent_version", sa.String(length=32), nullable=False),
        sa.Column("transcript", sa.Text(), nullable=True),
        sa.Column(
            "chunks_total", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("chunks_done", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "chunk_texts",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("provider", sa.String(length=32), nullable=True),
        sa.Column("model", sa.String(length=255), nullable=True),
        sa.Column("summary", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("minutes_table_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("minutes_record_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("minutes_error", sa.Text(), nullable=True),
        sa.Column("error_stage", sa.String(length=32), nullable=True),
        sa.Column("error_reason", sa.Text(), nullable=True),
        sa.Column("retention_delete_after", sa.DateTime(timezone=True), nullable=True),
        sa.Column("audio_deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_api_key_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "chunks_total >= 0 AND chunks_done >= 0 AND chunks_done <= chunks_total",
            name="ck_meeting_recordings_chunks",
        ),
        sa.CheckConstraint("size_bytes > 0", name="ck_meeting_recordings_size"),
        sa.CheckConstraint(
            "status IN ('uploaded', 'transcribing', 'transcribed', 'summarizing',"
            " 'done', 'failed')",
            name="ck_meeting_recordings_status",
        ),
        sa.ForeignKeyConstraint(
            ["consent_attested_by"], ["users.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["meeting_id"], ["meetings.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["minutes_table_id"], ["virtual_tables.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"], ["organizations.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_meeting_recordings_organization_id",
        "meeting_recordings",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_meeting_recordings_user_id", "meeting_recordings", ["user_id"], unique=False
    )
    op.create_index(
        "ix_meeting_recordings_org_user_created",
        "meeting_recordings",
        ["organization_id", "user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_meeting_recordings_retention",
        "meeting_recordings",
        ["retention_delete_after"],
        unique=False,
    )
    op.drop_constraint("ck_agent_kind", "agents", type_="check")
    op.create_check_constraint("ck_agent_kind", "agents", _KINDS)


def downgrade() -> None:
    # Minutes agents go first, or the narrower check refuses the rows.
    op.execute("DELETE FROM agents WHERE kind = 'minutes'")
    op.drop_constraint("ck_agent_kind", "agents", type_="check")
    op.create_check_constraint("ck_agent_kind", "agents", _KINDS_BEFORE)
    op.drop_index("ix_meeting_recordings_retention", table_name="meeting_recordings")
    op.drop_index(
        "ix_meeting_recordings_org_user_created", table_name="meeting_recordings"
    )
    op.drop_index("ix_meeting_recordings_user_id", table_name="meeting_recordings")
    op.drop_index(
        "ix_meeting_recordings_organization_id", table_name="meeting_recordings"
    )
    op.drop_table("meeting_recordings")
    op.drop_constraint(
        "ck_organization_meeting_recording_retention", "organizations", type_="check"
    )
    op.drop_column("organizations", "meeting_recording_retention_days")
    op.drop_column("organizations", "meeting_minutes_columns")
    op.drop_constraint(
        "fk_organizations_meeting_minutes_table", "organizations", type_="foreignkey"
    )
    op.drop_column("organizations", "meeting_minutes_table_id")
