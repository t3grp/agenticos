"""Keep what each person said they would do, until they say it is settled.

`personal_follow_ups` is one row per promise, reminder or loose end read from the
person's own private chats, with their words and the message they stand in. Three
columns on the Overview tables pace that reading, beside the ones that pace grouping:
when a model was last asked, how many of those calls in a row failed, and how far
each chat was read. The last is a message's `ordinal`, not its date, because the
prompt and the answer of one turn share a date.

Additive: no existing row is read or changed. Every chat starts unread, and only the
last few days of it are ever looked at. Dropping the table loses the follow-ups.

Revision ID: 0523_personal_follow_ups
Revises: 0522_merge_t3_v11350
Create Date: 2026-12-30
"""

import sqlalchemy as sa

from alembic import op

revision: str = "0523_personal_follow_ups"
down_revision: str = "0522_merge_t3_v11350"
branch_labels: None = None
depends_on: None = None


def _owner(column: str, table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column],
        [f"{table}.id"],
        name=op.f(f"personal_follow_ups_{column}_fkey"),
        ondelete="CASCADE",
    )


def upgrade() -> None:
    # The foreign keys briefly lock busy tables; give up rather than queue behind a
    # long transaction with every later write waiting behind this one.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "personal_follow_ups",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=False),
        sa.Column("message_id", sa.UUID(), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("offer", sa.String(length=200), server_default="", nullable=False),
        sa.Column("quote", sa.String(length=400), nullable=False),
        sa.Column("said_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_all_day", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="open", nullable=False),
        sa.Column("remind_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('open', 'done', 'dismissed')", name="ck_personal_follow_up_status"
        ),
        _owner("organization_id", "organizations"),
        _owner("user_id", "users"),
        _owner("conversation_id", "conversations"),
        _owner("message_id", "messages"),
        sa.PrimaryKeyConstraint("id", name=op.f("personal_follow_ups_pkey")),
    )
    for column in ("user_id", "conversation_id", "message_id"):
        op.create_index(
            op.f(f"personal_follow_ups_{column}_idx"), "personal_follow_ups", [column], unique=False
        )
    op.create_index(
        "personal_follow_ups_person_status_idx",
        "personal_follow_ups",
        ["organization_id", "user_id", "status"],
        unique=False,
    )
    op.add_column(
        "overview_profiles", sa.Column("followed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "overview_profiles",
        sa.Column("follow_failures", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column("overview_placements", sa.Column("followed_to", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column("overview_placements", "followed_to")
    op.drop_column("overview_profiles", "follow_failures")
    op.drop_column("overview_profiles", "followed_at")
    op.drop_table("personal_follow_ups")
