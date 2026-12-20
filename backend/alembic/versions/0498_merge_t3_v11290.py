"""Join the fork head with the upstream 1.128.0/1.129.0 migration chain.

Upstream 1.128.0 added `0492_drop_departed_member_grants` through
`0496_models_manage` and 1.129.0 added `0497_interactions_model_api`,
all on top of `0491_tool_call_ui_visibility`, while the fork head
`0492_merge_t3_v11260` already joins that same upstream revision.
This merge revision only re-joins the two heads into one; it carries
no operations of its own. Note `0492_drop_departed_member_grants`
deletes departed members' grants and its downgrade does not restore
them.

Revision ID: 0498_merge_t3_v11290
Revises: 0492_merge_t3_v11260, 0497_interactions_model_api
Create Date: 2026-12-19
"""

revision: str = "0498_merge_t3_v11290"
down_revision: tuple[str, str] = (
    "0492_merge_t3_v11260",
    "0497_interactions_model_api",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
