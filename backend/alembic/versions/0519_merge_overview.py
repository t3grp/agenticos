"""Join the Overview page with the fork's 1.134.0 head.

`0515_overview_page` keeps its id and its parent: Betty OS shipped it with
1.132.0, so a new number would create its tables there a second time.
This revision only joins the two heads; it carries no operations.

Revision ID: 0519_merge_overview
Revises: 0515_overview_page, 0518_merge_t3_v11340
"""

revision: str = "0519_merge_overview"
down_revision: tuple[str, str] = (
    "0515_overview_page",
    "0518_merge_t3_v11340",
)
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
