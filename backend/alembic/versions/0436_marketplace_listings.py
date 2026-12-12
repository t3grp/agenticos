"""Marketplace listing store: published package versions (issue #416).

One immutable row per package id + version, manifest stored whole, state
listed/unlisted/revoked. Curated packages authored in the repository keep
working without a row; a listing row for the same package id is the newer
published version source.

Revision ID: 0436_marketplace_listings
Revises: 0435_react_artifact_versions
Create Date: 2026-12-12
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0436_marketplace_listings"
down_revision: str = "0435_react_artifact_versions"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.create_table(
        "marketplace_listings",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("package_id", sa.String(length=160), nullable=False),
        sa.Column("version", sa.String(length=32), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="listed"),
        sa.Column("publisher_organization_id", sa.UUID(), nullable=False),
        sa.Column("publisher_user_id", sa.UUID(), nullable=True),
        sa.Column("manifest", postgresql.JSONB(), nullable=False),
        sa.Column("manifest_hash", sa.String(length=64), nullable=False),
        sa.Column("state_reason", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["publisher_organization_id"], ["organizations.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["publisher_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("package_id", "version"),
    )
    op.create_index("ix_marketplace_listings_package_id", "marketplace_listings", ["package_id"])
    op.create_index("ix_marketplace_listings_state", "marketplace_listings", ["state"])


def downgrade() -> None:
    op.drop_index("ix_marketplace_listings_state", table_name="marketplace_listings")
    op.drop_index("ix_marketplace_listings_package_id", table_name="marketplace_listings")
    op.drop_table("marketplace_listings")
