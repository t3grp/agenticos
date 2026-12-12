"""Pause an agent without archiving it (#219).

Three nullable columns on `agents`: when it was paused, who paused it and
why. Orthogonal to `status` on purpose - a published agent stays published
while paused, so resuming needs no republish and unarchiving cannot
silently unpause. `paused_at` alone decides; the other two are the record
an operator reads. Existing rows are unpaused, which null already says, so
nothing is backfilled.

A trigger fire skipped because its agent is paused records the bounded
reason `agent_paused` in `trigger_attempts`, beside `agent_unavailable`:
the two read differently to an operator - one resumes itself when the
agent does, the other needs the routine repaired - so the CHECK grows the
new value rather than reusing the old one.

Revision ID: 0434_agent_pause
Revises: 0433_record_page_body
Create Date: 2026-12-12
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0434_agent_pause"
down_revision: str = "0433_record_page_body"
branch_labels: None = None
depends_on: None = None

_ATTEMPT_REASONS = (
    "reason IN ('platform_identity_required', 'source_review_required', "
    "'agent_unavailable', {paused}'preparation_failed', 'previous_run_active')"
)


def upgrade() -> None:
    op.add_column("agents", sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "agents",
        sa.Column(
            "paused_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column("agents", sa.Column("pause_reason", sa.Text(), nullable=True))
    op.drop_constraint("ck_trigger_attempt_reason", "trigger_attempts", type_="check")
    op.create_check_constraint(
        "ck_trigger_attempt_reason",
        "trigger_attempts",
        _ATTEMPT_REASONS.format(paused="'agent_paused', "),
    )


def downgrade() -> None:
    # Attempts recorded while paused would violate the narrower CHECK; they
    # are bounded history, and the closest old reason is the honest mapping.
    op.execute(
        "UPDATE trigger_attempts SET reason = 'agent_unavailable' "
        "WHERE reason = 'agent_paused'"
    )
    op.drop_constraint("ck_trigger_attempt_reason", "trigger_attempts", type_="check")
    op.create_check_constraint(
        "ck_trigger_attempt_reason",
        "trigger_attempts",
        _ATTEMPT_REASONS.format(paused=""),
    )
    op.drop_column("agents", "pause_reason")
    op.drop_column("agents", "paused_by_user_id")
    op.drop_column("agents", "paused_at")
