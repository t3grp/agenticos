"""An organization opt-out for the deployment-managed Bifrost model (#509).

On for every organization: the managed profile is provisioned deployment-wide
when BIFROST_API_KEY/BIFROST_MODEL are configured. Off hides it and refuses
runs on it. The key and endpoint stay deployment-scoped.

Revision ID: 0442_org_bifrost_model
Revises: 0441_network_targets
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0442_org_bifrost_model"
down_revision: str | Sequence[str] | None = "0441_network_targets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column(
            "bifrost_model_enabled", sa.Boolean(), nullable=False, server_default="true"
        ),
    )


def downgrade() -> None:
    op.drop_column("organizations", "bifrost_model_enabled")
