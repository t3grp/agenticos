"""Join the fork head with the upstream 1.133.0 migration chain.

Upstream 1.133.0 added `0513_feishu_channel`,
`0514_skill_github_sources` and `0515_document_groups` on top of
`0512_chat_source_rooms`, while the fork head
`0514_defer_account_delete_fks` sits on `0513_merge_t3_v11320`. This
merge revision only re-joins the two heads into one; it carries no
operations of its own. Note the upstream steps are not all freely
reversible: the `0513_feishu_channel` downgrade refuses to discard
Feishu bindings and bots (remove them first), and the
`0514_skill_github_sources` downgrade drops the GitHub links and
recorded commits while keeping the skills.

Revision ID: 0516_merge_t3_v11330
Revises: 0514_defer_account_delete_fks, 0515_document_groups
Create Date: 2026-12-25
"""

revision: str = "0516_merge_t3_v11330"
down_revision: tuple[str, str] = (
    "0514_defer_account_delete_fks",
    "0515_document_groups",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
