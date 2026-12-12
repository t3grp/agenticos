"""Meetings slice 5: consent, retention and access (issue #457).

Notice templates and transcript/minutes retention on the organization,
visibility/sharing/legal-hold/exclusion on recordings, the email notice
and opt-out stamp on bots, and an append-only consent record table.
Existing recordings keep owner-only visibility and no transcript or
minutes deadline: nothing already captured is widened or expired by
this migration.

Revision ID: 0440_meeting_consent_retention
Revises: 0439_meeting_diarization
Create Date: 2026-12-13
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0440_meeting_consent_retention"
down_revision: str = "0439_meeting_diarization"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column("meeting_transcript_retention_days", sa.Integer(), nullable=True),
    )
    op.add_column(
        "organizations",
        sa.Column("meeting_minutes_retention_days", sa.Integer(), nullable=True),
    )
    op.add_column(
        "organizations",
        sa.Column(
            "meeting_recording_visibility",
            sa.String(16),
            nullable=False,
            server_default=sa.text("'owner'"),
        ),
    )
    op.add_column(
        "organizations",
        sa.Column(
            "meeting_notice_chat_template",
            sa.Text(),
            nullable=False,
            server_default=sa.text("''"),
        ),
    )
    op.add_column(
        "organizations",
        sa.Column(
            "meeting_notice_email_template",
            sa.Text(),
            nullable=False,
            server_default=sa.text("''"),
        ),
    )
    op.create_check_constraint(
        "ck_organization_meeting_transcript_retention",
        "organizations",
        "meeting_transcript_retention_days IS NULL"
        " OR meeting_transcript_retention_days >= 1",
    )
    op.create_check_constraint(
        "ck_organization_meeting_minutes_retention",
        "organizations",
        "meeting_minutes_retention_days IS NULL OR meeting_minutes_retention_days >= 1",
    )
    op.create_check_constraint(
        "ck_organization_meeting_visibility",
        "organizations",
        "meeting_recording_visibility IN ('owner', 'attendees', 'org')",
    )

    op.add_column(
        "meeting_recordings",
        sa.Column(
            "visibility",
            sa.String(16),
            nullable=False,
            server_default=sa.text("'owner'"),
        ),
    )
    op.add_column(
        "meeting_recordings",
        sa.Column(
            "attendee_emails",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "meeting_recordings",
        sa.Column(
            "shared_user_ids",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    for name in (
        "transcript_delete_after",
        "minutes_delete_after",
        "transcript_deleted_at",
        "minutes_deleted_at",
        "legal_hold_at",
        "excluded_at",
    ):
        op.add_column(
            "meeting_recordings",
            sa.Column(name, sa.DateTime(timezone=True), nullable=True),
        )
    op.add_column(
        "meeting_recordings",
        sa.Column(
            "legal_hold",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "meeting_recordings",
        sa.Column(
            "legal_hold_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "meeting_recordings",
        sa.Column(
            "legal_hold_reason",
            sa.String(512),
            nullable=False,
            server_default=sa.text("''"),
        ),
    )
    op.create_check_constraint(
        "ck_meeting_recordings_visibility",
        "meeting_recordings",
        "visibility IN ('owner', 'attendees', 'org')",
    )
    op.drop_constraint(
        "ck_meeting_recordings_status", "meeting_recordings", type_="check"
    )
    op.create_check_constraint(
        "ck_meeting_recordings_status",
        "meeting_recordings",
        "status IN ('uploaded', 'transcribing', 'transcribed', 'summarizing',"
        " 'done', 'failed', 'excluded')",
    )

    op.add_column(
        "meeting_bots",
        sa.Column(
            "notice_email",
            sa.Text(),
            nullable=False,
            server_default=sa.text("''"),
        ),
    )
    op.add_column(
        "meeting_bots",
        sa.Column("opt_out_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "meeting_consent_records",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "meeting_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("meetings.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "bot_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("meeting_bots.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "recording_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("meeting_recordings.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("channel", sa.String(16), nullable=False),
        sa.Column(
            "actor_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("attendee_hash", sa.String(64), nullable=True),
        sa.Column(
            "consent_version",
            sa.String(32),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column(
            "template_fingerprint",
            sa.String(16),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column(
            "details",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('attestation', 'notice', 'opt_out', 'opt_out_withdrawn')",
            name="ck_meeting_consent_kind",
        ),
        sa.CheckConstraint(
            "channel IN ('upload', 'bot', 'chat', 'email', 'console')",
            name="ck_meeting_consent_channel",
        ),
    )
    op.create_index(
        "ix_meeting_consent_records_organization_id",
        "meeting_consent_records",
        ["organization_id"],
    )
    op.create_index(
        "ix_meeting_consent_org_meeting",
        "meeting_consent_records",
        ["organization_id", "meeting_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("meeting_consent_records")
    op.drop_column("meeting_bots", "opt_out_at")
    op.drop_column("meeting_bots", "notice_email")
    op.drop_constraint(
        "ck_meeting_recordings_status", "meeting_recordings", type_="check"
    )
    op.create_check_constraint(
        "ck_meeting_recordings_status",
        "meeting_recordings",
        "status IN ('uploaded', 'transcribing', 'transcribed', 'summarizing',"
        " 'done', 'failed')",
    )
    op.drop_constraint(
        "ck_meeting_recordings_visibility", "meeting_recordings", type_="check"
    )
    for name in (
        "legal_hold_reason",
        "legal_hold_by",
        "legal_hold",
        "excluded_at",
        "legal_hold_at",
        "minutes_deleted_at",
        "transcript_deleted_at",
        "minutes_delete_after",
        "transcript_delete_after",
        "shared_user_ids",
        "attendee_emails",
        "visibility",
    ):
        op.drop_column("meeting_recordings", name)
    for name in (
        "ck_organization_meeting_visibility",
        "ck_organization_meeting_minutes_retention",
        "ck_organization_meeting_transcript_retention",
    ):
        op.drop_constraint(name, "organizations", type_="check")
    for name in (
        "meeting_notice_email_template",
        "meeting_notice_chat_template",
        "meeting_recording_visibility",
        "meeting_minutes_retention_days",
        "meeting_transcript_retention_days",
    ):
        op.drop_column("organizations", name)
