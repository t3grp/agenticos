"""Join the fork head with the upstream 1.138.0 migration chain.

Upstream 1.137.0/1.138.0 added `0525_workflow_started_by_person` and
`0526_watch_check_found_nothing` on top of
`0524_own_account_approvals`, while the fork head
`0526_merge_shared_memory_phase1` joins Shared Memory Phase 0/1 with
the upstream 1.136.0 chain. The upstream numbering collides with the
fork merge revision 0526; upstream files are never renumbered. This
merge revision only re-joins the two heads into one; it carries no
operations of its own.

Revision ID: 0527_merge_t3_v11380
Revises: 0526_merge_shared_memory_phase1, 0526_watch_check_found_nothing
Create Date: 2027-01-01
"""

revision: str = "0527_merge_t3_v11380"
down_revision: tuple[str, str] = (
    "0526_merge_shared_memory_phase1",
    "0526_watch_check_found_nothing",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
