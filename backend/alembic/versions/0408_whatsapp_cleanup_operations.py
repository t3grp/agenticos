"""Keep cleanup operation intent across crashes and uncertain HTTP outcomes."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0408_whatsapp_cleanup_operations"
down_revision: str | None = "0407_whatsapp_bridge_owner"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "whatsapp_cleanup_operations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("cleanup_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("generation", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_epoch", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "kind IN ('stop', 'erase')", name=op.f("whatsapp_cleanup_operations_kind_check")
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'uncertain', 'settled')",
            name=op.f("whatsapp_cleanup_operations_state_check"),
        ),
    )
    op.create_index(
        "ix_whatsapp_cleanup_operations_generation",
        "whatsapp_cleanup_operations",
        ["account_id", "generation", "state"],
    )


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM whatsapp_cleanup_operations WHERE state <> 'settled') THEN
                RAISE EXCEPTION 'Cannot remove unresolved WhatsApp cleanup operations';
            END IF;
        END $$
    """)
    op.drop_index(
        "ix_whatsapp_cleanup_operations_generation", table_name="whatsapp_cleanup_operations"
    )
    op.drop_table("whatsapp_cleanup_operations")
