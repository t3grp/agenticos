"""React artifact versions: a third media type (issue #411, slice 3).

A React artifact version stores one JSON envelope - the submitted TSX
project and the HTML built from it at publish - under the media type
`application/vnd.agenticos.react-app+json` (38 characters, past the old
32). Existing HTML and Markdown versions are untouched: the column only
widens and the CHECK only gains a value, so every stored row still
validates and serves exactly as before.

Downgrade refuses while React versions exist rather than deleting pages
somebody published; remove or republish those artifacts as HTML first.

Revision ID: 0433_react_artifact_versions
Revises: 0432_merge_t3_v11200
Create Date: 2026-12-12
"""

import sqlalchemy as sa

from alembic import op

revision: str = "0433_react_artifact_versions"
down_revision: str = "0432_merge_t3_v11200"
branch_labels: None = None
depends_on: None = None

_REACT = "application/vnd.agenticos.react-app+json"
_CONSTRAINT = "ck_artifact_version_media_type"


def upgrade() -> None:
    op.alter_column(
        "artifact_versions",
        "media_type",
        existing_type=sa.String(length=32),
        type_=sa.String(length=64),
        existing_nullable=False,
    )
    op.drop_constraint(_CONSTRAINT, "artifact_versions", type_="check")
    op.create_check_constraint(
        _CONSTRAINT,
        "artifact_versions",
        f"media_type IN ('text/html', 'text/markdown', '{_REACT}')",
    )


def downgrade() -> None:
    connection = op.get_bind()
    react = connection.execute(
        sa.text("SELECT count(*) FROM artifact_versions WHERE media_type = :react"),
        {"react": _REACT},
    ).scalar_one()
    if react:
        raise RuntimeError(
            f"{react} React artifact version(s) exist; republish or delete "
            "those artifacts before downgrading past 0433."
        )
    op.drop_constraint(_CONSTRAINT, "artifact_versions", type_="check")
    op.create_check_constraint(
        _CONSTRAINT,
        "artifact_versions",
        "media_type IN ('text/html', 'text/markdown')",
    )
    op.alter_column(
        "artifact_versions",
        "media_type",
        existing_type=sa.String(length=64),
        type_=sa.String(length=32),
        existing_nullable=False,
    )
