"""Join the fork head with the upstream 1.135.0 migration chain.

Upstream 1.135.0 added `0518_rag_document_progress`,
`0519_rooms_enabled`, `0520_speech_service_connections` and
`0521_zalo_channel` on top of `0517_mcp_identity`, while the fork
head `0519_merge_overview` joins the 1.134.0 chain with the fork's
Overview tables. The upstream numbering collides with fork revisions
0518/0519; upstream files are never renumbered. This merge revision
only re-joins the two heads into one; it carries no operations of
its own. Note the upstream steps are not all freely reversible: the
`0520_speech_service_connections` downgrade stops while a `speech`
connection exists or an organization transcribes on one, and the
`0521_zalo_channel` downgrade deletes Zalo bots and their bindings.

Revision ID: 0522_merge_t3_v11350
Revises: 0519_merge_overview, 0521_zalo_channel
Create Date: 2026-12-30
"""

revision: str = "0522_merge_t3_v11350"
down_revision: tuple[str, str] = (
    "0519_merge_overview",
    "0521_zalo_channel",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
