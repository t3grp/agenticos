"""Let an organization opt in to the Captain surface.

Off by default: Captain ships beside Overview, Today and Chat, and an
Owner or Admin turns it on per organization. No data moves either way.
"""

import sqlalchemy as sa

from alembic import op

revision = "0529_captain_enabled"
down_revision = "0528_shared_memory_task_leases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column("captain_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("organizations", "captain_enabled")
