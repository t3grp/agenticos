"""Allow the personal WhatsApp surface on a channel exposure."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0403_whatsapp_personal_exposure"
down_revision: str | None = "0402_mfa_totp_carryover"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SURFACE_CHECK = "agent_exposures_ck_exposure_surface_check"
# 'whatsapp', 'google_chat' and 'feishu' arrived on other branches; they stay
# in both lists so re-running this migration at head refuses no existing row.
_OLD = "surface IN ('slack', 'telegram', 'mattermost', 'teams', 'discord', 'sms', 'email', 'imessage', 'matrix', 'whatsapp', 'google_chat', 'feishu')"
_NEW = "surface IN ('slack', 'telegram', 'mattermost', 'teams', 'discord', 'sms', 'email', 'imessage', 'matrix', 'whatsapp_personal', 'whatsapp', 'google_chat', 'feishu')"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_constraint(op.f(_SURFACE_CHECK), "agent_exposures", type_="check")
    op.alter_column(
        "agent_exposures",
        "surface",
        existing_type=sa.String(16),
        type_=sa.String(32),
        existing_nullable=False,
    )
    op.create_check_constraint(op.f(_SURFACE_CHECK), "agent_exposures", _NEW)


def downgrade() -> None:
    # PostgreSQL refuses the old constraint while personal exposures remain;
    # never silently delete or reassign an owner's channel during rollback.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_constraint(op.f(_SURFACE_CHECK), "agent_exposures", type_="check")
    op.create_check_constraint(op.f(_SURFACE_CHECK), "agent_exposures", _OLD)
    op.alter_column(
        "agent_exposures",
        "surface",
        existing_type=sa.String(32),
        type_=sa.String(16),
        existing_nullable=False,
    )
