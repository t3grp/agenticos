"""Join WhatsApp and 1.111.0 migration heads."""

revision: str = "0415_merge_whatsapp_v11100"
down_revision: tuple[str, str] = ("0412_merge_whatsapp_v11080", "0414_merge_t3_v11100")
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
