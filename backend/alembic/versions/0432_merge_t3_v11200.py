"""Join the upstream 1.119.0-1.120.0 history with the t3 history.

Upstream's new revisions since the fork head are a linear chain off
`0428_workflow_input_notices`: `0429_document_parser_readers` (the reading
state on `chat_files`, the attachment reader on `organizations`, a `model`
column on `service_connections`, and the rename of
`docling_connection_id` to `parser_connection_id` in stored ingestion
configuration), `0430_app_task_conversation` (`conversation_id` on
`app_tasks`) and `0431_node_attempt_stand_in` (`node_attempts.stand_in`
and `workflow_runs.reused_node_ids`).

Unlike the 1.116.0-1.118.1 range, none of these revisions touches the
notification event-type CHECKs (`ck_notifications_event_type`,
`ck_notification_preferences_event_type`): the three CHECKs 0429 adds
are new constraints on new columns (`vision_model` on
`service_connections`, `attachment_reader` on `organizations`,
`read_status` on `chat_files`), so the fork's four event types
(`approval_expired`, `room_mention`, `room_thread_reply`,
`invitation_received`) from the `0418_merge_t3_v11130` union are not
narrowed by this sync and no in-place edit of the upstream files was
needed. The models (`notification.py`, `notification_preference.py`)
are unchanged in this range. Neither revision touches the
exposure-surface CHECK, so `whatsapp_personal` survives untouched.

This merge revision carries no operations of its own: it only joins the two
heads into one.

Revision ID: 0432_merge_t3_v11200
Revises: 0430_merge_wa_v11181, 0431_node_attempt_stand_in
Create Date: 2026-12-11
"""

revision: str = "0432_merge_t3_v11200"
down_revision: tuple[str, str] = (
    "0430_merge_wa_v11181",
    "0431_node_attempt_stand_in",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
