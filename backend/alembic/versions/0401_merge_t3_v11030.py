"""Join the upstream 1.101.0-1.103.0 history with the t3 history.

The merge preserves both parent revisions and applies no schema changes itself.
"""

revision: str = "0401_merge_t3_v11030"
down_revision: tuple[str, str] = (
    "0400_sync_manual_schedule",
    "0395_whatsapp_personal",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
