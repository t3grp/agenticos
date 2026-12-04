"""Distinguish verified local erasure from legacy unverified tombstones."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0405_whatsapp_verified_erasure"
down_revision: str | None = "0404_whatsapp_personal_cleanup"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "whatsapp_personal_cleanups",
        sa.Column("local_erasure_verified_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("whatsapp_personal_cleanups", "local_erasure_verified_at")
