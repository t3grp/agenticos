"""Join the fork head with the upstream 1.136.0 migration chain.

Upstream 1.136.0 added `0522_model_member_assertion`,
`0523_workflow_agent_stop` and `0524_own_account_approvals` on top of
`0521_zalo_channel`, while the fork head `0523_shared_memory` adds the
Shared Memory Phase 0 tables on top of `0522_merge_t3_v11350`. The
upstream numbering collides with the fork revision 0523; upstream files
are never renumbered. This merge revision only re-joins the two heads
into one; it carries no operations of its own. Note the upstream
`0524_own_account_approvals` downgrade drops the own-account approval
columns, and on this fork `members_approve_own_accounts` defaults off
so decide authority stays privileged or own-run until an organization
opts in.

Revision ID: 0525_merge_t3_v11360
Revises: 0523_shared_memory, 0524_own_account_approvals
Create Date: 2026-12-31
"""

revision: str = "0525_merge_t3_v11360"
down_revision: tuple[str, str] = (
    "0523_shared_memory",
    "0524_own_account_approvals",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
