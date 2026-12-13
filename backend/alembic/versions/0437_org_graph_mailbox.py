"""An organization switch for read-only Graph mailbox polling (#469).

`organizations.graph_mailbox_enabled` is off for every organization: workflow
steps may poll a Microsoft Graph mailbox only where an Owner or Admin has
turned it on in organization settings, after the Entra application account
(`Mail.Read` only) and its mailbox access policy are reviewed. It replaces a
deployment-wide environment flag, so one organization opting in changes
nothing for another; switching it off refuses publish and execution at once
and leaves the connected account and its vault credential where they were.

Revision ID: 0437_org_graph_mailbox
Revises: 0436_marketplace_listings
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0437_org_graph_mailbox"
down_revision: str | Sequence[str] | None = "0436_marketplace_listings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column("graph_mailbox_enabled", sa.Boolean(), nullable=False, server_default="false"),
    )


def downgrade() -> None:
    op.drop_column("organizations", "graph_mailbox_enabled")
