"""Meetings slice 3: a bot that joins an opted-in meeting (issue #457).

`meeting_bots` is one bot per detected meeting, opted in by its owner with
the same consent attestation as an upload, joining under a display name
that says it records. The organization gains the bot switch (off by
default), the provider and its region, the display name, and vault
references for the provider API key and webhook secret - references only,
never values. `meeting_recordings` gains where a recording came from and
the provider recording id that makes a bot import idempotent.

Revision ID: 0438_meeting_bots
Revises: 0437_meeting_recordings
Create Date: 2026-12-13
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0438_meeting_bots"
down_revision: str = "0437_meeting_recordings"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column(
            "meeting_bot_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "organizations",
        sa.Column(
            "meeting_bot_provider",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'recall'"),
        ),
    )
    op.add_column(
        "organizations",
        sa.Column(
            "meeting_bot_region",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'us-east-1'"),
        ),
    )
    op.add_column(
        "organizations",
        sa.Column(
            "meeting_bot_name",
            sa.String(length=255),
            nullable=False,
            server_default=sa.text("''"),
        ),
    )
    for column in ("meeting_bot_api_key_secret_id", "meeting_bot_webhook_secret_id"):
        op.add_column(
            "organizations",
            sa.Column(column, postgresql.UUID(as_uuid=True), nullable=True),
        )
        op.create_foreign_key(
            op.f(f"organizations_{column}_fkey"),
            "organizations",
            "organization_secrets",
            [column],
            ["id"],
            ondelete="SET NULL",
        )
    op.create_check_constraint(
        "ck_organization_meeting_bot_provider",
        "organizations",
        "meeting_bot_provider IN ('recall', 'fake')",
    )
    op.add_column(
        "meeting_recordings",
        sa.Column(
            "source",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'upload'"),
        ),
    )
    op.add_column(
        "meeting_recordings",
        sa.Column("provider_recording_id", sa.String(length=255), nullable=True),
    )
    op.create_unique_constraint(
        "uq_meeting_recordings_provider_recording",
        "meeting_recordings",
        ["provider_recording_id"],
    )
    op.create_check_constraint(
        "ck_meeting_recordings_source",
        "meeting_recordings",
        "source IN ('upload', 'bot')",
    )
    op.create_table(
        "meeting_bots",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("provider_bot_id", sa.String(length=255), nullable=True),
        sa.Column("provider_recording_id", sa.String(length=255), nullable=True),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'scheduled'"),
        ),
        sa.Column("title", sa.String(length=512), nullable=False, server_default=sa.text("''")),
        sa.Column("bot_name", sa.String(length=255), nullable=False),
        sa.Column("notice", sa.Text(), nullable=False),
        sa.Column("join_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consent_attested_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("consent_attested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consent_version", sa.String(length=32), nullable=False),
        sa.Column("recording_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("error_reason", sa.Text(), nullable=True),
        sa.Column("last_event_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_api_key_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["meeting_id"], ["meetings.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["consent_attested_by"], ["users.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["recording_id"], ["meeting_recordings.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("meeting_id", name="uq_meeting_bots_meeting"),
        sa.UniqueConstraint(
            "provider", "provider_bot_id", name="uq_meeting_bots_provider_bot"
        ),
        sa.CheckConstraint(
            "provider IN ('recall', 'fake')", name="ck_meeting_bots_provider"
        ),
        sa.CheckConstraint(
            "status IN ('scheduled', 'joining', 'waiting_room', 'recording',"
            " 'importing', 'done', 'join_failed', 'waiting_room_timeout',"
            " 'provider_error', 'cancelled')",
            name="ck_meeting_bots_status",
        ),
    )
    op.create_index(
        "ix_meeting_bots_organization_id", "meeting_bots", ["organization_id"]
    )
    op.create_index("ix_meeting_bots_user_id", "meeting_bots", ["user_id"])
    op.create_index(
        "ix_meeting_bots_org_user_created",
        "meeting_bots",
        ["organization_id", "user_id", "created_at"],
    )
    op.create_index("ix_meeting_bots_due", "meeting_bots", ["status", "join_at"])


def downgrade() -> None:
    op.drop_table("meeting_bots")
    op.drop_constraint(
        "ck_meeting_recordings_source", "meeting_recordings", type_="check"
    )
    op.drop_constraint(
        "uq_meeting_recordings_provider_recording",
        "meeting_recordings",
        type_="unique",
    )
    op.drop_column("meeting_recordings", "provider_recording_id")
    op.drop_column("meeting_recordings", "source")
    op.drop_constraint(
        "ck_organization_meeting_bot_provider", "organizations", type_="check"
    )
    for column in ("meeting_bot_webhook_secret_id", "meeting_bot_api_key_secret_id"):
        op.drop_constraint(
            op.f(f"organizations_{column}_fkey"), "organizations", type_="foreignkey"
        )
        op.drop_column("organizations", column)
    for column in (
        "meeting_bot_name",
        "meeting_bot_region",
        "meeting_bot_provider",
        "meeting_bot_enabled",
    ):
        op.drop_column("organizations", column)
