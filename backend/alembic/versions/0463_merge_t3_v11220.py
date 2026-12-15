"""Join the upstream 1.121.0-1.122.0 history with the t3 history.

Upstream's new revisions since the fork head are a linear chain off
`0428_workflow_input_notices`: `0429_calendar_timeline_views` through
`0462_fill_write_time` (Tables calendar/timeline views, record comments
and history, agent column fills, the memory overhaul, message reactions,
table imports, tool-approval plan/call-id, workflow-run notify). The
fork chain since `0432_merge_t3_v11200` runs `0433_record_page_body`
through `0441_network_targets` (record page body, agent pause, React
artifact versions, marketplace listings, org Graph mailbox, record
files, org malware scan, org Tailscale switch, shared network targets).

Two upstream revisions rewrite the notification event-type CHECKs
(`ck_notifications_event_type`, `ck_notification_preferences_event_type`):
`0436_table_column_fills` adds `table_cells_review` and
`0441_memory_inbox_and_objects` adds `memory_deadline_change`. As in the
1.118.1 sync, their value lists were unioned in place with the fork's
four event types (`approval_expired`, `room_mention`,
`room_thread_reply`, `invitation_received`) so the rewrites do not
narrow the CHECKs the `0418_merge_t3_v11130` union established. Neither
revision touches the exposure-surface CHECK, so `whatsapp_personal`
survives untouched.

Upstream `0452_routines_trust_agent_on` and
`0453_proactivity_on_by_default` flip three organization defaults on for
new organizations; the fork keeps all three off until an organization
decides (routine trust stays an operator's decision), so those revisions
leave the server defaults at false here and the model defaults match.
Existing organizations keep their values either way.

This merge revision carries no operations of its own: it only joins the
two heads into one.

Revision ID: 0463_merge_t3_v11220
Revises: 0441_network_targets, 0462_fill_write_time
Create Date: 2026-12-14
"""

revision: str = "0463_merge_t3_v11220"
down_revision: tuple[str, str] = (
    "0441_network_targets",
    "0462_fill_write_time",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
