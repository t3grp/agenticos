"""Join the deployed personal WhatsApp history with upstream 1.118.1.

The two existing parents stay unchanged; this revision changes no schema.
"""

revision: str = "0430_merge_wa_v11181"
down_revision: tuple[str, str] = ("0418_whatsapp_boot_history", "0429_merge_t3_v11181")
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
