"""Join the upstream 1.109.0-1.110.0 history with the t3 history.

Upstream's 0412_mention_notifications and 0401_google_chat_channel each rewrite
a CHECK constraint to upstream's own list, dropping the fork's values:
`room_mention`, `room_thread_reply`, `invitation_received` (and
`approval_expired`) from the notification event types, and
`whatsapp_personal` from the exposure surfaces. The models keep the union of
both sides, so this merge revision rewrites both CHECKs to the union after
the upstream revisions run, keeping the database and the models in agreement.

A deployment whose rows already hold a fork value still fails earlier, at
0412 or 0401, because Postgres validates a new CHECK against existing rows:
delete or convert `room_mention`, `room_thread_reply`,
`invitation_received` and `approval_expired` notification rows, and
`whatsapp_personal` exposures, before upgrading, or keep this branch's
earlier revisions. The downgrade restores upstream's narrowed CHECKs and
fails the same way while such rows exist.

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
    "'workflow_log_alert', 'room_mention', 'room_thread_reply', 'invitation_received', 'mentioned'"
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
    "'whatsapp_personal', 'google_chat'"
)
# Upstream's 0401 list: the union above without the fork's surface.
_UPSTREAM_SURFACES = (
    "'slack', 'telegram', 'mattermost', 'teams', 'discord', 'sms', 'email', 'imessage', 'matrix', "
    "'google_chat'"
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
    _event_types(_UPSTREAM_EVENT_TYPES)
    _surfaces(_UPSTREAM_SURFACES)
