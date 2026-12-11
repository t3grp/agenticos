"""Join WhatsApp cleanup and the 1.108.0 migration chains."""

revision: str = "0412_merge_whatsapp_v11080"
down_revision: tuple[str, str] = ("0408_whatsapp_cleanup_operations", "0411_merge_t3_v11080")
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
