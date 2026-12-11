"""Persist one QR admission per new WhatsApp linking generation."""

import sqlalchemy as sa

from alembic import op

revision: str = "0416_whatsapp_qr_guard"
down_revision: str = "0415_merge_whatsapp_v11100"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing attempts have no trustworthy record of previously served codes.
    op.add_column(
        "whatsapp_personal_accounts",
        sa.Column(
            "pairing_qr_guard_ready", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.add_column(
        "whatsapp_personal_accounts",
        sa.Column("pairing_qr_digest", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM whatsapp_personal_accounts WHERE pairing_qr_guard_ready) THEN
                RAISE EXCEPTION 'Cannot remove an active WhatsApp QR admission guard';
            END IF;
        END $$
    """)
    op.drop_column("whatsapp_personal_accounts", "pairing_qr_digest")
    op.drop_column("whatsapp_personal_accounts", "pairing_qr_guard_ready")
