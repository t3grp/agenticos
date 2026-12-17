"""Deterministic check gate on scheduled routines (#552).

A schedule may carry a shell command that runs in the agent's sandbox
workspace before each fire: exit 0 fires, non-zero skips the occurrence,
and a timeout or error skips it too (fail-closed) while counting toward
the routine's auto-stop limit. The columns are the gate itself
(`check_command`, `check_timeout_seconds`) and its most recent verdict
(`last_check_status` / `last_check_at` / `last_check_output_excerpt`), so
the routines list can say why a fire did or did not happen.

`trigger_attempts` learns the gate's outcomes in the same revision: a
check skip is an activation that stopped before a run existed, exactly
what that table records, so its status/stage/reason CHECKs widen to
`skipped` / `check` / `skipped_by_check`, `check_timeout`, `check_error`.

Existing rows take the defaults: no command (no gate, behaviour
unchanged) and a 30-second timeout for whenever one is set.

Revision ID: 0469_routine_check_gate
Revises: 0468_merge_t3_v11232
Create Date: 2026-12-17
"""

import sqlalchemy as sa

from alembic import op

revision: str = "0469_routine_check_gate"
down_revision: str = "0468_merge_t3_v11232"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.add_column("agent_triggers", sa.Column("check_command", sa.Text(), nullable=True))
    op.add_column(
        "agent_triggers",
        sa.Column(
            "check_timeout_seconds",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("30"),
        ),
    )
    op.add_column("agent_triggers", sa.Column("last_check_status", sa.String(32), nullable=True))
    op.add_column(
        "agent_triggers",
        sa.Column("last_check_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "agent_triggers", sa.Column("last_check_output_excerpt", sa.Text(), nullable=True)
    )
    op.create_check_constraint(
        "ck_trigger_check_timeout",
        "agent_triggers",
        "check_timeout_seconds BETWEEN 1 AND 300",
    )
    op.create_check_constraint(
        "ck_trigger_last_check_status",
        "agent_triggers",
        "last_check_status IS NULL OR last_check_status IN "
        "('passed', 'skipped_by_check', 'timeout', 'error')",
    )
    op.create_check_constraint(
        "ck_trigger_check_command_length",
        "agent_triggers",
        "check_command IS NULL OR char_length(check_command) <= 4000",
    )
    op.drop_constraint("ck_trigger_attempt_status", "trigger_attempts", type_="check")
    op.create_check_constraint(
        "ck_trigger_attempt_status",
        "trigger_attempts",
        "status IN ('blocked', 'failed', 'skipped')",
    )
    op.drop_constraint("ck_trigger_attempt_stage", "trigger_attempts", type_="check")
    op.create_check_constraint(
        "ck_trigger_attempt_stage",
        "trigger_attempts",
        "stage IN ('source_review', 'preparation', 'check')",
    )
    op.drop_constraint("ck_trigger_attempt_reason", "trigger_attempts", type_="check")
    op.create_check_constraint(
        "ck_trigger_attempt_reason",
        "trigger_attempts",
        "reason IN ('platform_identity_required', 'source_review_required', "
        "'agent_unavailable', 'agent_paused', 'preparation_failed', "
        "'previous_run_active', 'skipped_by_check', 'check_timeout', 'check_error')",
    )


def downgrade() -> None:
    # Rows the widened CHECKs admitted cannot be represented by the old
    # ones; they are gate outcomes with no pre-gate meaning, so they go.
    op.execute("DELETE FROM trigger_attempts WHERE stage = 'check'")
    op.drop_constraint("ck_trigger_attempt_reason", "trigger_attempts", type_="check")
    op.create_check_constraint(
        "ck_trigger_attempt_reason",
        "trigger_attempts",
        "reason IN ('platform_identity_required', 'source_review_required', "
        "'agent_unavailable', 'agent_paused', 'preparation_failed', "
        "'previous_run_active')",
    )
    op.drop_constraint("ck_trigger_attempt_stage", "trigger_attempts", type_="check")
    op.create_check_constraint(
        "ck_trigger_attempt_stage",
        "trigger_attempts",
        "stage IN ('source_review', 'preparation')",
    )
    op.drop_constraint("ck_trigger_attempt_status", "trigger_attempts", type_="check")
    op.create_check_constraint(
        "ck_trigger_attempt_status",
        "trigger_attempts",
        "status IN ('blocked', 'failed')",
    )
    op.drop_constraint("ck_trigger_check_command_length", "agent_triggers", type_="check")
    op.drop_constraint("ck_trigger_last_check_status", "agent_triggers", type_="check")
    op.drop_constraint("ck_trigger_check_timeout", "agent_triggers", type_="check")
    op.drop_column("agent_triggers", "last_check_output_excerpt")
    op.drop_column("agent_triggers", "last_check_at")
    op.drop_column("agent_triggers", "last_check_status")
    op.drop_column("agent_triggers", "check_timeout_seconds")
    op.drop_column("agent_triggers", "check_command")
