"""Give every table record a free-form page body.

A record was only its fields; free-form context needed a `rich_text` column
added per table, which many tables do not have and which a user can rename or
archive. `body_markdown` is the Notion-style page below the fields, present on
every record in every table with no schema change, and `body_revision` is its
own revision so a body edit neither needs nor moves the record revision.

Both columns are additive with server defaults, so existing records need no
backfill and read as an empty body at revision 0. The length check matches
the `rich_text` cell ceiling the API enforces.

Revision ID: 0433_record_page_body
Revises: 0432_merge_t3_v11200
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0433_record_page_body"
down_revision: str | None = "0432_merge_t3_v11200"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "virtual_table_records",
        sa.Column("body_markdown", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column(
        "virtual_table_records",
        sa.Column("body_revision", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        op.f("virtual_table_records_body_revision_check"),
        "virtual_table_records",
        "body_revision >= 0",
    )
    op.create_check_constraint(
        op.f("virtual_table_records_body_markdown_length_check"),
        "virtual_table_records",
        "char_length(body_markdown) <= 100000",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("virtual_table_records_body_markdown_length_check"),
        "virtual_table_records",
        type_="check",
    )
    op.drop_constraint(
        op.f("virtual_table_records_body_revision_check"), "virtual_table_records", type_="check"
    )
    op.drop_column("virtual_table_records", "body_revision")
    op.drop_column("virtual_table_records", "body_markdown")
