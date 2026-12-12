"""Record page body history: bounded prior-body snapshots (#388 slice 5).

One row per retained prior body, bound to its record by composite foreign
key so reads and restores follow the record's authority and rows cascade
with the record. Snapshots are coalesced per autosave burst and pruned to
the newest 50 per record in the write path; this migration only creates
the table. The tenant RLS policies match the Tables family installed by
0328, fingerprints included, as 0436 did for attachments.

Downgrade drops the snapshots: history is a convenience for restoring a
live page, and the current body on each record is untouched.

Revision ID: 0437_record_body_history
Revises: 0436_record_body_attachments
Create Date: 2026-12-12
"""

import hashlib
import json

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0437_record_body_history"
down_revision: str = "0436_record_body_attachments"
branch_labels: None = None
depends_on: None = None

_TABLE = "virtual_table_body_history"
_GUARD = "t3os_tables_tenant_guard"
_ACCESS = "t3os_tables_tenant_access"
_VERSION = "t3os.tables.rls.v1"
_EXPRESSION = (
    "(organization_id = NULLIF(current_setting('t3os.organization_id', true), '')::uuid) "
    "OR (COALESCE(pg_catalog.pg_has_role(current_user, "
    "pg_catalog.to_regrole('t3os_tables_maintenance'), 'MEMBER'), false))"
)


def _install_policies(connection: sa.Connection) -> None:
    for policy in (_GUARD, _ACCESS):
        op.execute(sa.text(f'DROP POLICY IF EXISTS "{policy}" ON public."{_TABLE}"'))
    op.execute(
        sa.text(
            f'CREATE POLICY "{_GUARD}" ON public."{_TABLE}" AS RESTRICTIVE '
            f"FOR ALL TO PUBLIC USING ({_EXPRESSION}) WITH CHECK ({_EXPRESSION})"
        )
    )
    op.execute(
        sa.text(
            f'CREATE POLICY "{_ACCESS}" ON public."{_TABLE}" AS PERMISSIVE '
            "FOR ALL TO PUBLIC USING (true) WITH CHECK (true)"
        )
    )
    rows = connection.execute(
        sa.text(
            "SELECT p.polname, p.polqual::text AS qual, p.polwithcheck::text AS check, "
            "p.polpermissive AS permissive, p.polcmd::text AS cmd, p.polroles AS roles, "
            "pg_catalog.current_setting('server_version_num') AS server_version "
            "FROM pg_catalog.pg_policy AS p "
            "JOIN pg_catalog.pg_class AS c ON c.oid = p.polrelid "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relname = :name"
        ),
        {"name": _TABLE},
    ).mappings()
    for row in rows:
        definition = [row[key] for key in ("qual", "check", "permissive", "cmd", "roles")]
        digest = hashlib.sha256(
            json.dumps(definition, separators=(",", ":")).encode()
        ).hexdigest()
        major = int(row["server_version"]) // 10000
        stamp = f"{_VERSION}.pg{major}:{digest}"
        policy = row["polname"]
        op.execute(sa.text(f'COMMENT ON POLICY "{policy}" ON public."{_TABLE}" IS \'{stamp}\''))


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("table_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("record_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("body_revision", sa.Integer(), nullable=False),
        sa.Column("body_markdown", sa.Text(), nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "body_revision >= 0",
            name="virtual_table_body_history_body_history_revision_check",
        ),
        sa.CheckConstraint(
            "char_length(body_markdown) <= 100000",
            name="virtual_table_body_history_body_history_markdown_length_check",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name="virtual_table_body_history_actor_user_id_fkey",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "table_id", "record_id"],
            [
                "virtual_table_records.organization_id",
                "virtual_table_records.table_id",
                "virtual_table_records.id",
            ],
            name="virtual_table_body_history_record_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="virtual_table_body_history_pkey"),
        sa.UniqueConstraint(
            "record_id",
            "body_revision",
            name="uq_virtual_table_body_history_record_revision",
        ),
    )
    op.create_index(
        "virtual_table_body_history_organization_id_idx",
        _TABLE,
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "virtual_table_body_history_record_idx",
        _TABLE,
        ["organization_id", "table_id", "record_id", "body_revision"],
        unique=False,
    )
    _install_policies(op.get_bind())


def downgrade() -> None:
    op.drop_table(_TABLE)
