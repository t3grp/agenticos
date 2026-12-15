"""Join the org Bifrost model revision with the 1.122.0 sync head.

`0442_org_bifrost_model` landed on `t3` after the upstream 1.122.0 sync
branch was cut, chained off `0441_network_targets`. The sync head
`0464_tables_rls_new_tables` already joins that fork chain (through
`0463_merge_t3_v11220`), so this merge revision only re-joins the two
heads into one; it carries no operations of its own.

Revision ID: 0465_merge_t3_bifrost
Revises: 0442_org_bifrost_model, 0464_tables_rls_new_tables
Create Date: 2026-12-15
"""

revision: str = "0465_merge_t3_bifrost"
down_revision: tuple[str, str] = (
    "0442_org_bifrost_model",
    "0464_tables_rls_new_tables",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
