"""Carry fork TOTP enrolments onto the upstream MFA columns.

Upstream 1.101.0 (0394_user_totp) stores the sealed TOTP secret in
``users.totp_secret`` with ``totp_secret_key_version`` and
``totp_last_step``; the fork's own TOTP (0305_mfa_totp, 0305a) kept the same
envelope in ``totp_secret_encrypted`` / ``totp_key_version`` /
``totp_last_counter`` behind a separate ``totp_enabled`` flag. The envelope
format is identical on both sides (a vault-sealed seed), so an enrolled
account moves across unchanged - only the column names change.

Only accounts with ``totp_enabled`` carry over: the fork stored the secret
during enrolment before the authenticator proved itself, and upstream treats
a present secret as an enabled factor, so an unproved setup must be dropped
rather than silently enabling a second factor the user never confirmed.
Recovery-code hashes live in the shared ``totp_recovery_hashes`` column and
need no copy.

The fork's ``magic_link_claims`` table (0355) goes away with this revision
too: upstream 1.101.0 replaced the claim-table flow with a single-use
``users.magic_link_nonce`` (0399), and nothing reads the table any more.
"""

import sqlalchemy as sa

from alembic import op

revision: str = "0402_mfa_totp_carryover"
down_revision: str | None = "0401_merge_t3_v11030"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE users SET totp_secret = totp_secret_encrypted, "
            "totp_secret_key_version = totp_key_version, "
            "totp_last_step = totp_last_counter "
            "WHERE totp_enabled IS TRUE AND totp_secret_encrypted IS NOT NULL"
        )
    )
    op.drop_column("users", "totp_secret_encrypted")
    op.drop_column("users", "totp_key_version")
    op.drop_column("users", "totp_last_counter")
    op.drop_column("users", "totp_enabled")
    op.drop_index("magic_link_claims_user_id_idx", table_name="magic_link_claims")
    op.drop_table("magic_link_claims")


def downgrade() -> None:
    op.add_column("users", sa.Column("totp_secret_encrypted", sa.String(1000), nullable=True))
    op.add_column("users", sa.Column("totp_key_version", sa.Integer(), nullable=True))
    op.add_column("users", sa.Column("totp_last_counter", sa.Integer(), nullable=True))
    op.add_column(
        "users",
        sa.Column("totp_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.execute(
        sa.text(
            "UPDATE users SET totp_secret_encrypted = totp_secret, "
            "totp_key_version = totp_secret_key_version, "
            "totp_last_counter = totp_last_step, totp_enabled = TRUE "
            "WHERE totp_secret IS NOT NULL"
        )
    )
    op.create_table(
        "magic_link_claims",
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("credential_version", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("token_hash"),
    )
    op.create_index("magic_link_claims_user_id_idx", "magic_link_claims", ["user_id"], unique=False)
