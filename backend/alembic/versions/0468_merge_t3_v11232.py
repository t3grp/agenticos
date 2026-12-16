"""Join the fork head with the upstream 1.123.2 migration chain.

Upstream 1.123.0 added `0463_file_storage_limits` through
`0467_pending_embed_files` on top of `0462_fill_write_time`, while the
fork head `0465_merge_t3_bifrost` already joins that same upstream
revision through `0463_merge_t3_v11220`. This merge revision only
re-joins the two heads into one; it carries no operations of its own.
None of the upstream 1.123 revisions rewrite a CHECK constraint, so the
fork notification event types and the `whatsapp_personal` exposure
surface are untouched.

Revision ID: 0468_merge_t3_v11232
Revises: 0465_merge_t3_bifrost, 0467_pending_embed_files
Create Date: 2026-12-16
"""

revision: str = "0468_merge_t3_v11232"
down_revision: tuple[str, str] = (
    "0465_merge_t3_bifrost",
    "0467_pending_embed_files",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
