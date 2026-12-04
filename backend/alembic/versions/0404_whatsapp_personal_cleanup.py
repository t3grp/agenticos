"""Keep retryable logout state across owner and organization cascades."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0404_whatsapp_personal_cleanup"
down_revision: str | None = "0403_whatsapp_personal_exposure"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "whatsapp_personal_accounts",
        sa.Column("bridge_start_lease_until", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "whatsapp_personal_accounts",
        sa.Column("cleanup_generation", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_table(
        "whatsapp_personal_cleanups",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("generation", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("auth_state_encrypted", sa.Text(), nullable=True),
        sa.Column("secret_key_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("start_lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error_code", sa.String(length=48), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'failed', 'manual_removal_required', 'local_erased')",
            name=op.f("whatsapp_personal_cleanups_ck_whatsapp_personal_cleanup_status_check"),
        ),
        sa.CheckConstraint(
            "secret_key_version >= 1",
            name=op.f("whatsapp_personal_cleanups_ck_whatsapp_personal_cleanup_key_version_check"),
        ),
        sa.CheckConstraint(
            "last_error_code IS NULL OR last_error_code IN "
            "('logout_unconfirmed', 'bridge_unavailable', 'auth_state_invalid')",
            name=op.f("whatsapp_personal_cleanups_ck_whatsapp_personal_cleanup_error_code_check"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_whatsapp_personal_cleanups")),
        sa.UniqueConstraint(
            "account_id", "generation", name=op.f("uq_whatsapp_personal_cleanup_generation")
        ),
    )
    op.create_index(
        "ix_whatsapp_personal_cleanup_owner",
        "whatsapp_personal_cleanups",
        ["organization_id", "owner_user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_whatsapp_personal_cleanup_due",
        "whatsapp_personal_cleanups",
        ["status", "next_attempt_at"],
        unique=False,
    )
    op.execute(
        """
        CREATE FUNCTION preserve_whatsapp_personal_cleanup_before_delete()
        RETURNS trigger AS $$
        DECLARE cleanup_status text;
        BEGIN
            IF NOT (
                OLD.state = 'pairing'
                AND OLD.auth_state_encrypted IS NULL
                AND OLD.pairing_qr_encrypted IS NULL
                AND OLD.linked_at IS NULL
                AND OLD.self_jid IS NULL
                AND OLD.bridge_start_lease_until IS NULL
            ) AND NOT EXISTS (
                SELECT 1 FROM whatsapp_personal_cleanups
                WHERE account_id = OLD.id
                  AND generation = COALESCE(OLD.cleanup_generation, OLD.authorization_generation)
            ) THEN
                cleanup_status := CASE
                    WHEN OLD.auth_state_encrypted IS NULL THEN 'manual_removal_required'
                    ELSE 'pending'
                END;
                INSERT INTO whatsapp_personal_cleanups (
                    id, organization_id, owner_user_id, account_id, generation,
                    auth_state_encrypted, secret_key_version, status, attempt_count,
                    next_attempt_at, expires_at, created_at
                ) VALUES (
                    gen_random_uuid(), OLD.organization_id, OLD.owner_user_id, OLD.id,
                    COALESCE(OLD.cleanup_generation, OLD.authorization_generation), OLD.auth_state_encrypted,
                    OLD.secret_key_version, cleanup_status, 0,
                    CASE WHEN cleanup_status = 'pending' THEN now() ELSE NULL END,
                    CASE WHEN cleanup_status = 'pending'
                        THEN now() + interval '30 days'
                        ELSE now() + interval '90 days'
                    END,
                    now()
                ) ON CONFLICT (account_id, generation) DO NOTHING;
            END IF;

            DELETE FROM channel_identities
            WHERE platform = 'whatsapp_personal' AND server_url = OLD.id::text;
            DELETE FROM channel_bots
            WHERE id = OLD.id AND platform = 'whatsapp_personal';
            RETURN OLD;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER whatsapp_personal_cleanup_before_delete
        BEFORE DELETE ON whatsapp_personal_accounts
        FOR EACH ROW EXECUTE FUNCTION preserve_whatsapp_personal_cleanup_before_delete()
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM whatsapp_personal_cleanups) THEN
                RAISE EXCEPTION 'Cannot downgrade while personal WhatsApp cleanup records exist';
            END IF;
        END
        $$
        """
    )
    op.execute(
        "DROP TRIGGER IF EXISTS whatsapp_personal_cleanup_before_delete ON whatsapp_personal_accounts"
    )
    op.execute("DROP FUNCTION IF EXISTS preserve_whatsapp_personal_cleanup_before_delete()")
    op.drop_index("ix_whatsapp_personal_cleanup_due", table_name="whatsapp_personal_cleanups")
    op.drop_index("ix_whatsapp_personal_cleanup_owner", table_name="whatsapp_personal_cleanups")
    op.drop_table("whatsapp_personal_cleanups")
    op.drop_column("whatsapp_personal_accounts", "cleanup_generation")
    op.drop_column("whatsapp_personal_accounts", "bridge_start_lease_until")
