"""Record one-use bridge request IDs until their signed expiry."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0406_whatsapp_bridge_requests"
down_revision: str | None = "0405_whatsapp_verified_erasure"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "whatsapp_bridge_requests",
        sa.Column("request_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("boot_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("generation", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_whatsapp_bridge_requests_expires_at", "whatsapp_bridge_requests", ["expires_at"]
    )


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM whatsapp_bridge_requests WHERE expires_at > clock_timestamp()) THEN
                RAISE EXCEPTION 'Cannot remove unexpired WhatsApp bridge request IDs';
            END IF;
        END $$
    """)
    op.drop_index("ix_whatsapp_bridge_requests_expires_at", table_name="whatsapp_bridge_requests")
    op.drop_table("whatsapp_bridge_requests")
