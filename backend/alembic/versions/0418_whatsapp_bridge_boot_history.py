"""Persist every admitted bridge boot ID before enabling boot registration."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0418_whatsapp_boot_history"
down_revision: str = "0417_whatsapp_qr_sequence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Earlier versions did not preserve past boot IDs. A non-fresh registry has
    # unknowable history and cannot be made safe by recording only its head.
    # All older writers must remain stopped after the migration, too.
    op.execute("LOCK TABLE whatsapp_bridge_owner IN EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM whatsapp_bridge_owner WHERE epoch <> 0 OR boot_id IS NOT NULL) THEN
                RAISE EXCEPTION 'Cannot establish complete WhatsApp bridge boot history';
            END IF;
        END $$
    """)
    op.create_table(
        "whatsapp_bridge_boot_history",
        sa.Column("boot_id", postgresql.UUID(as_uuid=True), primary_key=True),
    )


def downgrade() -> None:
    # Serialize the emptiness check with registration until the drop commits.
    op.execute("LOCK TABLE whatsapp_bridge_owner IN EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM whatsapp_bridge_boot_history) THEN
                RAISE EXCEPTION 'Cannot remove WhatsApp bridge boot history';
            END IF;
        END $$
    """)
    op.drop_table("whatsapp_bridge_boot_history")
