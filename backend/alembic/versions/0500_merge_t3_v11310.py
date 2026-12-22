"""Join the fork head with the upstream 1.130.0/1.131.0 migration chain.

Upstream 1.130.0 added `0492_artifact_workspace` (on top of
`0491_tool_call_ui_visibility`), `0498_merge_artifact_workspace`
joining it with `0497_interactions_model_api`, and 1.131.0 added
`0499_artifact_files`, while the fork head `0498_merge_t3_v11290`
already joins `0497_interactions_model_api`. This merge revision
only re-joins the two heads into one; it carries no operations of
its own. The upstream steps are additive (new tables, a nullable
`resource_grants.discussion` column with a check constraint); none
deletes or rewrites existing rows.

Revision ID: 0500_merge_t3_v11310
Revises: 0498_merge_t3_v11290, 0499_artifact_files
Create Date: 2026-12-21
"""

revision: str = "0500_merge_t3_v11310"
down_revision: tuple[str, str] = (
    "0498_merge_t3_v11290",
    "0499_artifact_files",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
