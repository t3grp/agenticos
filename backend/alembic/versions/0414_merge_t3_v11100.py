"""Join the upstream 1.109.0-1.110.0 history with the t3 history.

The predecessor revisions retain both upstream and fork values. This merge
reasserts the combined checks after both histories have run.

The predecessor checks preserve fork values before this merge runs. Downgrade
keeps the union checks, as both predecessor histories remain active.

The `content_reported`, `workflow_input_requested`, `table_cells_review`
and `memory_deadline_change` event types joined after this revision
(0427, 0428, 0436, 0441) and are carried in the union below, in the
models' order: none of those revisions is an ancestor of this merge, so
this rewrite can run after them in upgrade order and must not narrow the
CHECKs below what they established (the same carry
`0418_merge_t3_v11130` makes; that merge rewrites the CHECKs again after
this one).

Revision ID: 0414_merge_t3_v11100
Revises: 0413_merge_chat_embedding, 0411_merge_t3_v11080
Create Date: 2026-12-06
"""

from alembic import op

revision: str = "0414_merge_t3_v11100"
down_revision: tuple[str, str] = (
    "0413_merge_chat_embedding",
    "0411_merge_t3_v11080",
)
branch_labels: None = None
depends_on: None = None

_EVENT_TYPES = (
    "'budget_exceeded', 'approval_requested', 'approval_expired', 'run_completed', 'run_failed', "
    "'ingestion_completed', 'ingestion_failed', 'usage_report', "
    "'agent_usage_report', 'security_event', 'configuration_changed', "
    "'announcement', 'artifact_version_published', 'resource_shared', "
    "'budget_warning', 'mcp_server_down', 'mcp_server_recovered', "
    "'background_task_paused', 'eval_suite_failed', 'promotion_overridden', "
    "'shared_change_applied', 'workflow_notification', "
    "'artifact_owner_changed', 'artifact_share_requested', "
    "'capability_requested', 'suggestion', 'finding', 'improvement_finished', "
    "'eval_suite_reevaluated', 'eval_run_finished', 'case_generation_finished', "
    "'workflow_log_alert', 'room_mention', 'room_thread_reply', 'invitation_received', 'mentioned', "
    "'channel_binding_requested', 'channel_binding_decided', "
    "'content_reported', 'workflow_input_requested', 'table_cells_review', "
    "'memory_deadline_change'"
)

# Upstream's 0412 list: the union above without the fork's event types.
_UPSTREAM_EVENT_TYPES = (
    "'budget_exceeded', 'approval_requested', 'run_completed', 'run_failed', "
    "'ingestion_completed', 'ingestion_failed', 'usage_report', "
    "'agent_usage_report', 'security_event', 'configuration_changed', "
    "'announcement', 'artifact_version_published', 'resource_shared', "
    "'budget_warning', 'mcp_server_down', 'mcp_server_recovered', "
    "'background_task_paused', 'eval_suite_failed', 'promotion_overridden', "
    "'shared_change_applied', 'workflow_notification', "
    "'artifact_owner_changed', 'artifact_share_requested', "
    "'capability_requested', 'suggestion', 'finding', 'improvement_finished', "
    "'eval_suite_reevaluated', 'eval_run_finished', 'case_generation_finished', "
    "'workflow_log_alert', 'mentioned'"
)

_EVENT_CHECKS = (
    ("notifications", "ck_notifications_event_type"),
    ("notification_preferences", "ck_notification_preferences_event_type"),
)

_SURFACE_CHECK = "agent_exposures_ck_exposure_surface_check"
_SURFACES = (
    "'slack', 'telegram', 'mattermost', 'teams', 'discord', 'sms', 'email', 'imessage', 'matrix', "
    "'whatsapp_personal', 'google_chat', 'whatsapp', 'feishu'"
)
# Upstream's 0401 list: the union above without the fork's surface.
_UPSTREAM_SURFACES = (
    "'slack', 'telegram', 'mattermost', 'teams', 'discord', 'sms', 'email', 'imessage', 'matrix', "
    "'google_chat', 'feishu'"
)


def _event_types(values: str) -> None:
    for table, name in _EVENT_CHECKS:
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, f"event_type IN ({values})")


def _surfaces(values: str) -> None:
    op.drop_constraint(op.f(_SURFACE_CHECK), "agent_exposures", type_="check")
    op.create_check_constraint(op.f(_SURFACE_CHECK), "agent_exposures", f"surface IN ({values})")


def upgrade() -> None:
    _event_types(_EVENT_TYPES)
    _surfaces(_SURFACES)


def downgrade() -> None:
    # Both predecessor histories remain active; retain their union.
    pass
