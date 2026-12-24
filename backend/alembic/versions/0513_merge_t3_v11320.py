"""Join the fork head with the upstream 1.132.0 migration chain.

Upstream 1.132.0 added `0500_user_statuses` through
`0512_chat_source_rooms` (presence/status, Rooms, Global room,
workspace file digests, approval reviewer decider, room calls,
quotes, polls) on top of `0499_artifact_files`, while the fork head
`0500_merge_t3_v11310` already joins `0499_artifact_files`. This
merge revision only re-joins the two heads into one; it carries no
operations of its own. Note the upstream steps are not all additive:
`0505_global_room` creates an open Global room in every qualifying
organization with all members in it, and the `0502_rooms` downgrade
deletes all rooms and their messages (restore a backup instead).

Revision ID: 0513_merge_t3_v11320
Revises: 0500_merge_t3_v11310, 0512_chat_source_rooms
Create Date: 2026-12-24
"""

revision: str = "0513_merge_t3_v11320"
down_revision: tuple[str, str] = (
    "0500_merge_t3_v11310",
    "0512_chat_source_rooms",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
