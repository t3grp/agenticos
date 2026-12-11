"""Track the latest durably ordered bridge QR event."""

import sqlalchemy as sa

from alembic import op

revision: str = "0417_whatsapp_qr_sequence"
down_revision: str = "0416_whatsapp_qr_guard"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "whatsapp_personal_accounts",
        sa.Column("pairing_qr_sequence", sa.BigInteger(), nullable=False, server_default="0"),
    )
    # Existing pairing attempts lack a journal sequence and cannot safely resume.
    op.execute(
        "UPDATE whatsapp_personal_accounts SET pairing_qr_guard_ready = false WHERE state = 'pairing'"
    )


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM whatsapp_personal_accounts WHERE pairing_qr_sequence <> 0) THEN
                RAISE EXCEPTION 'Cannot remove active WhatsApp QR sequence history';
            END IF;
        END $$
    """)
    op.drop_column("whatsapp_personal_accounts", "pairing_qr_sequence")
