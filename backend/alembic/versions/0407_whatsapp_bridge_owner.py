"""Record the boot fencing epoch for the owned WhatsApp bridge."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0407_whatsapp_bridge_owner"
down_revision: str | None = "0406_whatsapp_bridge_requests"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    owner = op.create_table(
        "whatsapp_bridge_owner",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("epoch", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("boot_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.CheckConstraint("id = 1", name=op.f("whatsapp_bridge_owner_singleton_check")),
    )
    op.bulk_insert(owner, [{"id": 1, "epoch": 0}])


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM whatsapp_bridge_owner WHERE boot_id IS NOT NULL) THEN
                RAISE EXCEPTION 'Cannot remove a registered WhatsApp bridge owner';
            END IF;
        END $$
    """)
    op.drop_table("whatsapp_bridge_owner")
