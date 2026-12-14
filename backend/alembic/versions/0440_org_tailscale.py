"""An organization switch for Tailscale network connections (#485).

`organizations.tailscale_enabled` is off for every organization: members may
enroll and use Tailscale network connections only where an Owner or Admin has
turned it on in organization settings, and only inside the deployment's
`TAILSCALE_ENABLED` ceiling - the effective gate is both, so one organization
opting in changes nothing for another and the deployment can still switch the
whole feature off. Switching it off refuses new enrollment and use at once;
existing connections stay readable, can still be paused or revoked, and
logout cleanup still settles.

Revision ID: 0440_org_tailscale
Revises: 0439_org_malware_scan
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0440_org_tailscale"
down_revision: str | Sequence[str] | None = "0439_org_malware_scan"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column("tailscale_enabled", sa.Boolean(), nullable=False, server_default="false"),
    )


def downgrade() -> None:
    op.drop_column("organizations", "tailscale_enabled")
