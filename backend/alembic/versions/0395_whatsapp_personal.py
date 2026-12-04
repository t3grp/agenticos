"""Add owner-scoped personal WhatsApp accounts and opt-in.

Session envelopes are owned by one organization member; the account UUID is
reserved for its corresponding channel bot identity.
The feature remains disabled for every organization until an administrator opts in.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0395_whatsapp_personal"
down_revision: str | None = "0394_merge_t3_v11000_smb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(
        "organizations",
        sa.Column(
            "whatsapp_personal_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.create_table(
        "whatsapp_personal_accounts",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "authorization_generation",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column(
            "state", sa.String(length=24), server_default=sa.text("'pairing'"), nullable=False
        ),
        sa.Column("self_jid", sa.String(length=255), nullable=True),
        sa.Column("consent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consent_version", sa.String(length=32), nullable=False),
        sa.Column("linked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("auth_state_encrypted", sa.Text(), nullable=True),
        sa.Column("allowed_chats_encrypted", sa.Text(), nullable=True),
        sa.Column("pairing_qr_encrypted", sa.Text(), nullable=True),
        sa.Column("pairing_qr_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("secret_key_version", sa.Integer(), nullable=False),
        sa.Column("last_error_code", sa.String(length=48), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("whatsapp_personal_accounts_pkey")),
        sa.UniqueConstraint(
            "organization_id", "owner_user_id", name="uq_whatsapp_personal_org_owner"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "owner_user_id"],
            ["organization_members.organization_id", "organization_members.user_id"],
            name="fk_whatsapp_personal_account_member",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "state IN ('pairing', 'authenticated', 'disconnected', 'error')",
            name=op.f("whatsapp_personal_accounts_ck_whatsapp_personal_state_check"),
        ),
        sa.CheckConstraint(
            "secret_key_version >= 1",
            name=op.f("whatsapp_personal_accounts_ck_whatsapp_personal_key_version_check"),
        ),
        sa.CheckConstraint(
            "(pairing_qr_encrypted IS NULL) = (pairing_qr_expires_at IS NULL)",
            name=op.f("whatsapp_personal_accounts_ck_whatsapp_personal_pairing_qr_pair_check"),
        ),
        sa.CheckConstraint(
            "last_error_code IS NULL OR last_error_code IN "
            "('state_write_failed', 'callback_failed', 'reconnect_failed', 'bridge_unavailable')",
            name=op.f("whatsapp_personal_accounts_ck_whatsapp_personal_error_code_check"),
        ),
    )
    op.create_index(
        "ix_whatsapp_personal_org_state",
        "whatsapp_personal_accounts",
        ["organization_id", "state"],
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE whatsapp_personal_accounts IN ACCESS EXCLUSIVE MODE")
    has_accounts = op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM whatsapp_personal_accounts)")
    )
    if has_accounts:
        raise RuntimeError("Unlink personal WhatsApp accounts before removing their session state")
    op.drop_index("ix_whatsapp_personal_org_state", table_name="whatsapp_personal_accounts")
    op.drop_table("whatsapp_personal_accounts")
    op.drop_column("organizations", "whatsapp_personal_enabled")
