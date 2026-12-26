"""Join the fork head with the upstream 1.134.0 migration chain.

Upstream 1.134.0 added `0516_tool_approval_judge` and
`0517_mcp_identity` on top of `0515_document_groups`, while the fork
head `0516_merge_t3_v11330` joins the 1.133.0 chain with the fork's
`0514_defer_account_delete_fks`. This merge revision only re-joins
the two heads into one; it carries no operations of its own. Note the
upstream steps are not all freely reversible: the
`0516_tool_approval_judge` downgrade stops while a judge's refusal is
recorded, and the `0517_mcp_identity` downgrade drops the identity
signing keys.

Revision ID: 0518_merge_t3_v11340
Revises: 0516_merge_t3_v11330, 0517_mcp_identity
Create Date: 2026-12-26
"""

revision: str = "0518_merge_t3_v11340"
down_revision: tuple[str, str] = (
    "0516_merge_t3_v11330",
    "0517_mcp_identity",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
