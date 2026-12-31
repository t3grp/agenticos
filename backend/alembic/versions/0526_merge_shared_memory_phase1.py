"""Join Shared Memory Phase 1 with the upstream 1.136.0 merge.

`0524_shared_memory_phase1` (fork, PR #611) adds run/conversation
provenance on top of `0523_shared_memory`, while
`0525_merge_t3_v11360` joins that same fork head with the upstream
1.136.0 chain. This merge revision only re-joins the two heads into
one; it carries no operations of its own.

Revision ID: 0526_merge_shared_memory_phase1
Revises: 0524_shared_memory_phase1, 0525_merge_t3_v11360
Create Date: 2026-12-31
"""

revision: str = "0526_merge_shared_memory_phase1"
down_revision: tuple[str, str] = (
    "0524_shared_memory_phase1",
    "0525_merge_t3_v11360",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
