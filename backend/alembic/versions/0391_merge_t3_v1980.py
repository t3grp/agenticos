"""Join the upstream 1.96.0/1.97.0/1.98.0 history with the t3 history.

The merge preserves both parent revisions and applies no schema changes itself.
"""

revision: str = "0391_merge_t3_v1980"
down_revision: tuple[str, str] = (
    "0390_event_delivery_history_idx",
    "0376_invitation_received",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
