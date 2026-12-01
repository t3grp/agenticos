"""Keep the member who authorized a scheduled SMB source outside its config.

Deletion clears the authority rather than transferring it. Existing sources
remain unbound and cannot acquire network access without an authorized update.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0377_smb_source_binding"
down_revision: str | None = "0376_invitation_received"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(
        "sync_sources", sa.Column("network_binding_user_id", postgresql.UUID(), nullable=True)
    )
    op.create_foreign_key(
        op.f("sync_sources_network_binding_user_id_fkey"),
        "sync_sources",
        "users",
        ["network_binding_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        op.f("sync_sources_network_binding_user_id_idx"),
        "sync_sources",
        ["network_binding_user_id"],
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_index(op.f("sync_sources_network_binding_user_id_idx"), table_name="sync_sources")
    op.drop_constraint(
        op.f("sync_sources_network_binding_user_id_fkey"), "sync_sources", type_="foreignkey"
    )
    op.drop_column("sync_sources", "network_binding_user_id")
