"""Meetings slice 4: speaker diarization (issue #457).

`meeting_recordings` gains whether its transcription was asked to label
speakers. The labels themselves live in the transcript and in each
chunk's segments (`chunk_texts` JSONB), so no segment table is owed:
nothing queries by speaker, and a segment's identity is scoped to the
chunk that produced it.

Revision ID: 0439_meeting_diarization
Revises: 0438_meeting_bots
Create Date: 2026-12-13
"""

import sqlalchemy as sa

from alembic import op

revision: str = "0439_meeting_diarization"
down_revision: str = "0438_meeting_bots"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.add_column(
        "meeting_recordings",
        sa.Column(
            "diarized",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    op.drop_column("meeting_recordings", "diarized")
