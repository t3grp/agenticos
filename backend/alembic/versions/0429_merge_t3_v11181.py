"""Join the upstream 1.116.0-1.118.1 history with the t3 history.

Upstream's new revisions since the fork head are a linear chain off
`0426_rag_document_parse_dispatch`: `0427_content_reports` (new
`content_reports` and `member_blocks` tables, `users.ai_processing_consented_at`,
and the `content_reported` notification type) and
`0428_workflow_input_notices` (the `workflow_input_requested` notification
type).

Both upstream revisions rewrite the notification event-type CHECKs
(`ck_notifications_event_type`, `ck_notification_preferences_event_type`)
to upstream's own lists, dropping the fork's event types
(`approval_expired`, `room_mention`, `room_thread_reply`,
`invitation_received`) from the `0418_merge_t3_v11130` union. Merged as-is,
the upgrade would narrow the CHECKs and fail against existing fork rows, so
this sync edits the two upstream files' `_BEFORE`/`_AFTER` lists in place
to keep the fork's four (marked `# t3`), and the CHECKs only ever widen
here. The considered alternative - a post-hoc merge revision rewriting the
CHECKs after the upgrade, deleting or converting the fork rows first (the
#354 pattern) - was rejected because it loses live `invitation_received`
rows. The models (`notification.py`, `notification_preference.py`) carry
the same union. Neither revision touches the exposure-surface CHECK, so
`whatsapp_personal` survives untouched.

Note the numbering: upstream's own revision `0427_content_reports` and the
fork's `0427_merge_t3_v11150` share the number 0427 but are different
revision IDs, so there is no collision.

This merge revision carries no operations of its own: it only joins the two
heads into one.

Revision ID: 0429_merge_t3_v11181
Revises: 0427_merge_t3_v11150, 0428_workflow_input_notices
Create Date: 2026-12-10
"""

revision: str = "0429_merge_t3_v11181"
down_revision: tuple[str, str] = (
    "0427_merge_t3_v11150",
    "0428_workflow_input_notices",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
