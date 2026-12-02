"""Join the 1.100.0 sync head with the SMB source binding head.

The merge preserves both parent revisions and applies no schema changes itself.
"""

revision: str = "0394_merge_t3_v11000_smb"
down_revision: tuple[str, str] = (
    "0393_merge_t3_v11000",
    "0392_smb_source_binding",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
