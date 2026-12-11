"""Join the upstream 1.106.0-1.108.0 history with the t3 history.

The merge preserves both parent revisions and applies no schema changes itself.
"""

revision: str = "0411_merge_t3_v11080"
down_revision: tuple[str, str] = (
    "0410_account_confirmation_policy",
    "0403_whatsapp_personal_exposure",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
