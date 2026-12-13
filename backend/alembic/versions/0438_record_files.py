"""Record files: file-column binaries on general file storage (#472).

One metadata row per record binary, bound to its record by composite
foreign key so downloads follow the record's authority and rows cascade
with the record. `column_id` names the file column whose cell lists the
file; NULL is a record-page attachment (#388 slice 3), which rebases onto
this table rather than keeping the separate store #449 drafted. Bytes
live in general file storage under
``table-attachments/{organization}/{table}/{record}/``; deletes queue that
prefix in the durable cleanup job. The tenant RLS policies match the
Tables family installed by 0328, fingerprints included, so the runtime
policy inventory accepts this table beside the rest.

0438, not 0437: the Graph mailbox switch (#479) claimed 0437 first, so
this takes the next number; whichever merges second points its
`down_revision` at the other before merging.

It also adds the organization caps a file column is narrowed by
(`table_file_max_bytes`, `table_file_max_per_cell`,
`table_file_allowed_extensions` on `organizations`, all null = no org
cap). Retention needs no column here: `table_files` joins the existing
per-class `organizations.retention_days` policy.

Downgrade refuses while files exist rather than orphaning stored
objects nobody can reach; delete the records (or the files) first.

Revision ID: 0438_record_files
Revises: 0436_marketplace_listings
Create Date: 2026-12-14
"""

import hashlib
import json

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0438_record_files"
down_revision: str = "0436_marketplace_listings"
branch_labels: None = None
depends_on: None = None

_TABLE = "virtual_table_record_files"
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
        digest = hashlib.sha256(json.dumps(definition, separators=(",", ":")).encode()).hexdigest()
        major = int(row["server_version"]) // 10000
        stamp = f"{_VERSION}.pg{major}:{digest}"
        policy = row["polname"]
        op.execute(sa.text(f'COMMENT ON POLICY "{policy}" ON public."{_TABLE}" IS \'{stamp}\''))


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column("table_file_max_bytes", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "organizations",
        sa.Column("table_file_max_per_cell", sa.Integer(), nullable=True),
    )
    op.add_column(
        "organizations",
        sa.Column(
            "table_file_allowed_extensions",
            postgresql.JSONB(none_as_null=True),
            nullable=True,
        ),
    )
    op.create_check_constraint(
        "ck_organization_table_file_max_bytes",
        "organizations",
        "table_file_max_bytes IS NULL OR table_file_max_bytes BETWEEN 1 AND 52428800",
    )
    op.create_check_constraint(
        "ck_organization_table_file_max_per_cell",
        "organizations",
        "table_file_max_per_cell IS NULL OR table_file_max_per_cell BETWEEN 1 AND 100",
    )
    op.create_table(
        _TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("table_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("record_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("column_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=100), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("storage_path", sa.String(length=500), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "size BETWEEN 1 AND 52428800",
            name="virtual_table_record_files_record_file_size_check",
        ),
        sa.CheckConstraint(
            "sha256 ~ '^[0-9a-f]{64}$'",
            name="virtual_table_record_files_record_file_sha256_check",
        ),
        sa.CheckConstraint(
            "mime_type IN ('image/png', 'image/jpeg', 'image/gif', 'image/webp', 'video/mp4', 'video/webm', 'audio/mpeg', 'audio/wav', "
            "'audio/mp4', 'audio/ogg', 'application/pdf', 'text/plain', "
            "'text/markdown', 'text/csv', 'application/msword', "
            "'application/vnd.ms-excel', 'application/vnd.ms-powerpoint', "
            "'application/vnd.openxmlformats-officedocument.wordprocessingml.document', "
            "'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', "
            "'application/vnd.openxmlformats-officedocument.presentationml.presentation', "
            "'application/vnd.oasis.opendocument.text', "
            "'application/vnd.oasis.opendocument.spreadsheet', "
            "'application/vnd.oasis.opendocument.presentation', 'application/zip')",
            name="virtual_table_record_files_record_file_type_check",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="virtual_table_record_files_created_by_fkey",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "table_id", "record_id"],
            [
                "virtual_table_records.organization_id",
                "virtual_table_records.table_id",
                "virtual_table_records.id",
            ],
            name="virtual_table_record_files_record_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="virtual_table_record_files_pkey"),
        sa.UniqueConstraint("storage_path", name="virtual_table_record_files_storage_path_key"),
    )
    op.create_index(
        "virtual_table_record_files_organization_id_idx",
        _TABLE,
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "virtual_table_record_files_record_idx",
        _TABLE,
        ["organization_id", "table_id", "record_id", "column_id"],
        unique=False,
    )
    op.create_index(
        "virtual_table_record_files_expiry_idx",
        _TABLE,
        ["organization_id", "expires_at"],
        unique=False,
        postgresql_where=sa.text("expires_at IS NOT NULL"),
    )
    _install_policies(op.get_bind())


def downgrade() -> None:
    connection = op.get_bind()
    files = connection.execute(sa.text(f"SELECT count(*) FROM {_TABLE}")).scalar_one()
    if files:
        raise RuntimeError(
            f"{files} record file(s) exist; delete them "
            "before downgrading past 0438, or their stored objects orphan."
        )
    op.drop_table(_TABLE)
    op.drop_constraint("ck_organization_table_file_max_per_cell", "organizations", type_="check")
    op.drop_constraint("ck_organization_table_file_max_bytes", "organizations", type_="check")
    op.drop_column("organizations", "table_file_allowed_extensions")
    op.drop_column("organizations", "table_file_max_per_cell")
    op.drop_column("organizations", "table_file_max_bytes")
