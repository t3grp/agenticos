"""Keep each person's Overview page: their agent, their groups and what they were told.

The page itself reads conversations, runs and delegated tasks. These three tables
hold only what it adds: `overview_profiles` is one row per member who opened it,
`overview_groups` the topics their chats were sorted under, and
`overview_placements` where each chat sits and which pause the person was already
told about. A placement is its own row rather than a column on `conversations`,
because a grouping belongs to one reader and a chat can have several.

Additive: no existing row is read or changed, and dropping the tables loses only
groupings, which are made again.

Revision ID: 0515_overview_page
Revises: 0514_defer_account_delete_fks
Create Date: 2026-12-24
"""

import sqlalchemy as sa

from alembic import op

revision: str = "0515_overview_page"
down_revision: str = "0514_defer_account_delete_fks"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    # The foreign keys briefly lock busy tables; give up rather than queue behind a
    # long transaction with every later write waiting behind this one.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "overview_groups",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("reason", sa.String(length=200), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("overview_groups_organization_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("overview_groups_user_id_fkey"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("overview_groups_pkey")),
        sa.UniqueConstraint("organization_id", "user_id", "name", name="uq_overview_group_name"),
    )
    op.create_index(
        op.f("overview_groups_user_id_idx"), "overview_groups", ["user_id"], unique=False
    )
    op.create_table(
        "overview_profiles",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("agent_id", sa.UUID(), nullable=True),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sorted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sort_failures", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["agents.id"],
            name=op.f("overview_profiles_agent_id_fkey"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("overview_profiles_organization_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("overview_profiles_user_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("organization_id", "user_id", name=op.f("overview_profiles_pkey")),
    )
    op.create_index(
        op.f("overview_profiles_agent_id_idx"), "overview_profiles", ["agent_id"], unique=False
    )
    op.create_index(
        "overview_profiles_opened_idx", "overview_profiles", ["opened_at"], unique=False
    )
    op.create_table(
        "overview_placements",
        sa.Column("conversation_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("group_id", sa.UUID(), nullable=True),
        sa.Column("is_sorted", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_chosen", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("raised_for", sa.String(length=80), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            name=op.f("overview_placements_conversation_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["overview_groups.id"],
            name=op.f("overview_placements_group_id_fkey"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("overview_placements_organization_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("overview_placements_user_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "conversation_id", "user_id", name=op.f("overview_placements_pkey")
        ),
    )
    op.create_index(
        op.f("overview_placements_group_id_idx"), "overview_placements", ["group_id"], unique=False
    )
    op.create_index(
        op.f("overview_placements_organization_id_idx"),
        "overview_placements",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        op.f("overview_placements_user_id_idx"), "overview_placements", ["user_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("overview_placements_user_id_idx"), table_name="overview_placements")
    op.drop_index(op.f("overview_placements_organization_id_idx"), table_name="overview_placements")
    op.drop_index(op.f("overview_placements_group_id_idx"), table_name="overview_placements")
    op.drop_table("overview_placements")
    op.drop_index("overview_profiles_opened_idx", table_name="overview_profiles")
    op.drop_index(op.f("overview_profiles_agent_id_idx"), table_name="overview_profiles")
    op.drop_table("overview_profiles")
    op.drop_index(op.f("overview_groups_user_id_idx"), table_name="overview_groups")
    op.drop_table("overview_groups")
