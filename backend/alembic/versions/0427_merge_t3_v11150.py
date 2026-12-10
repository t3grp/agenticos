"""Join the upstream 1.114.0-1.115.0 history with the t3 history.

Upstream's new revisions since the fork head are a linear chain off
`0417_member_setup`: `0418_retention_fk_indexes` (retention foreign-key
indexes, budget-sum index, lz4 parked state), `0419_routine_payload_fields`
(new `event_prompt_template` column plus its CHECK - a new constraint, not a
rewrite of any fork CHECK), `0420_agent_presence`, `0421_max_agents_per_chat`,
`0422_rag_picture_warn_cache`, `0423_rag_document_parse_state`,
`0424_rag_document_parse_pictures`, `0425_rag_document_pictures` (new
`rag_document_pictures` table; removes the retired
`image_description.cache_descriptions` switch from stored ingestion
configurations - the fork holds no live reference to that switch outside the
updated test asserting it is refused), and `0426_rag_document_parse_dispatch`.

None of `0418`-`0426` rewrites the notification event-type or exposure-surface
CHECKs, so the union those CHECKs carry from `0418_merge_t3_v11130` stands
unchanged and this merge revision carries no operations of its own: it only
joins the two heads into one.

Revision ID: 0427_merge_t3_v11150
Revises: 0418_merge_t3_v11130, 0426_rag_document_parse_dispatch
Create Date: 2026-12-09
"""

revision: str = "0427_merge_t3_v11150"
down_revision: tuple[str, str] = (
    "0418_merge_t3_v11130",
    "0426_rag_document_parse_dispatch",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
