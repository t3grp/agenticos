"""Join the upstream 1.99.0/1.100.0 history with the t3 history.

The merge preserves both parent revisions and applies no schema changes itself.
"""

revision: str = "0393_merge_t3_v11000"
down_revision: tuple[str, str] = (
    "0392_mcp_app_approvals",
    "0391_merge_t3_v1980",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
