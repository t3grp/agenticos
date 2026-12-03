"""Store each member's TOTP enrollment and consumed-code state.

Existing users have no factor. The seed is a user-bound vault envelope and
recovery codes are stored as hashes. A single user row serializes changes to
the factor and consumption of both types of code.

Fork divergence (t3): the fork already has ``users.totp_recovery_hashes``
from its own ``0305_mfa_totp`` migration, so this revision adds each column
only when it is missing. The downgrade likewise drops
``totp_recovery_hashes`` only when the fork's ``totp_secret_encrypted``
column is absent - on a fork database ``0305_mfa_totp`` owns that column and
its own downgrade removes it.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0394_user_totp"
down_revision: str | None = "0393_agent_use_only_grants"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns() -> set[str]:
    return {item["name"] for item in sa.inspect(op.get_bind()).get_columns("users")}


def upgrade() -> None:
    columns = _columns()
    if "totp_secret" not in columns:
        op.add_column("users", sa.Column("totp_secret", sa.Text(), nullable=True))
    if "totp_secret_key_version" not in columns:
        op.add_column("users", sa.Column("totp_secret_key_version", sa.Integer(), nullable=True))
    if "totp_last_step" not in columns:
        op.add_column("users", sa.Column("totp_last_step", sa.BigInteger(), nullable=True))
    if "totp_recovery_hashes" not in columns:
        op.add_column("users", sa.Column("totp_recovery_hashes", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    columns = _columns()
    # The fork's 0305_mfa_totp owns totp_recovery_hashes on fork databases;
    # only remove it here when the fork columns were never created.
    if "totp_recovery_hashes" in columns and "totp_secret_encrypted" not in columns:
        op.drop_column("users", "totp_recovery_hashes")
    if "totp_last_step" in columns:
        op.drop_column("users", "totp_last_step")
    if "totp_secret_key_version" in columns:
        op.drop_column("users", "totp_secret_key_version")
    if "totp_secret" in columns:
        op.drop_column("users", "totp_secret")
