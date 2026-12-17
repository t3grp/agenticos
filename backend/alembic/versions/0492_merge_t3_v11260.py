"""Join the fork head with the upstream 1.126.0 migration chain.

Upstream 1.126.0 added `0468_public_app_tasks` through
`0491_tool_call_ui_visibility` on top of `0467_pending_embed_files`,
while the fork head `0469_routine_check_gate` already joins that same
upstream revision through `0468_merge_t3_v11232`. This merge revision
only re-joins the two heads into one; it carries no operations of its
own. None of the upstream 1.126 revisions rewrite a CHECK constraint,
so the fork notification event types and the `whatsapp_personal`
exposure surface are untouched.

Revision ID: 0492_merge_t3_v11260
Revises: 0469_routine_check_gate, 0491_tool_call_ui_visibility
Create Date: 2026-12-17
"""

revision: str = "0492_merge_t3_v11260"
down_revision: tuple[str, str] = (
    "0469_routine_check_gate",
    "0491_tool_call_ui_visibility",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
