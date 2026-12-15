"""Extend the Tables tenant policy family to the tables upstream added since 0328.

Revision ID: 0464_tables_rls_new_tables
Revises: 0463_merge_t3_v11220

Record comments and their answers, agent column fills and their attempts, table
imports and automatic-number counters hold the same tenant data as the tables
0328 covered, so they join its policy family: same guard/access names, same
shapes, same fingerprints, installed without activating enforcement. A comment
or answer also names its record (and, for an answer, its comment) by a plain
foreign key, so its policy checks those parents belong to the same organization
and record, as the trigger and admission policies check theirs; a counter has
no organization of its own and follows its table, as a schema version does.

An operator who already activated enforcement enables and forces these six
tables after upgrading; until then the runtime refuses the partial family
rather than serving it. This migration creates no roles, changes no
credentials and deletes no legacy data. SQL and policy fingerprints are frozen
here, independent of mutable runtime code.
"""

import hashlib
import json

import sqlalchemy as sa

from alembic import op

revision: str = "0464_tables_rls_new_tables"
down_revision: str = "0463_merge_t3_v11220"
branch_labels: None = None
depends_on: None = None

_GUARD = "t3os_tables_tenant_guard"
_ACCESS = "t3os_tables_tenant_access"
_VERSION = "t3os.tables.rls.v1"
_ORGANIZATION = "organization_id = NULLIF(current_setting('t3os.organization_id', true), '')::uuid"
_MAINTENANCE = (
    "COALESCE(pg_catalog.pg_has_role(current_user, "
    "pg_catalog.to_regrole('t3os_tables_maintenance'), 'MEMBER'), false)"
)
_POLICIES = dict.fromkeys(
    (
        "table_column_fills",
        "table_fill_attempts",
        "table_imports",
    ),
    _ORGANIZATION,
)
_POLICIES.update(
    {
        "record_comments": (
            "organization_id = NULLIF(current_setting('t3os.organization_id', true), '')::uuid "
            "AND EXISTS (SELECT 1 FROM public.virtual_table_records AS parent "
            "WHERE parent.id = record_comments.record_id "
            "AND parent.organization_id = record_comments.organization_id "
            "AND parent.table_id = record_comments.table_id)"
        ),
        "record_comment_answers": (
            "organization_id = NULLIF(current_setting('t3os.organization_id', true), '')::uuid "
            "AND EXISTS (SELECT 1 FROM public.virtual_table_records AS parent "
            "WHERE parent.id = record_comment_answers.record_id "
            "AND parent.organization_id = record_comment_answers.organization_id) "
            "AND (comment_id IS NULL OR EXISTS "
            "(SELECT 1 FROM public.record_comments AS comment "
            "WHERE comment.id = record_comment_answers.comment_id "
            "AND comment.organization_id = record_comment_answers.organization_id "
            "AND comment.record_id = record_comment_answers.record_id))"
        ),
        "virtual_table_counters": (
            "EXISTS (SELECT 1 FROM public.virtual_tables AS parent "
            "WHERE parent.id = virtual_table_counters.table_id AND "
            "parent.organization_id = NULLIF(current_setting('t3os.organization_id', true), '')::uuid)"
        ),
    }
)


def _refuse_active(connection: sa.Connection) -> None:
    active = connection.scalar(
        sa.text(
            "SELECT count(*) FROM pg_catalog.pg_class AS c "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relname = ANY(:objects) "
            "AND (c.relrowsecurity OR c.relforcerowsecurity)"
        ),
        {"objects": list(_POLICIES)},
    )
    if active:
        raise RuntimeError(
            "Tables RLS is active on a table this migration covers. Drain every API/worker "
            "and explicitly disable and unforce it before installing or downgrading "
            "this migration."
        )


def _refuse_legacy_corruption(connection: sa.Connection) -> None:
    row = connection.execute(
        sa.text(
            "SELECT "
            "(SELECT count(*) FROM public.record_comments AS child "
            "JOIN public.virtual_table_records AS parent ON parent.id = child.record_id "
            "WHERE child.organization_id <> parent.organization_id "
            "OR child.table_id <> parent.table_id "
            "OR EXISTS (SELECT 1 FROM public.record_comments AS thread "
            "WHERE thread.id = child.parent_id "
            "AND (thread.organization_id <> child.organization_id "
            "OR thread.table_id <> child.table_id "
            "OR thread.record_id <> child.record_id))) AS comments, "
            "(SELECT count(*) FROM public.record_comment_answers AS child "
            "JOIN public.virtual_table_records AS parent ON parent.id = child.record_id "
            "LEFT JOIN public.record_comments AS comment ON comment.id = child.comment_id "
            "WHERE child.organization_id <> parent.organization_id "
            "OR (child.comment_id IS NOT NULL "
            "AND (comment.organization_id <> child.organization_id "
            "OR comment.record_id <> child.record_id))) AS answers"
        )
    ).one()
    if row.comments or row.answers:
        raise RuntimeError(
            f"Tables legacy parent mismatch: comments={row.comments}, answers={row.answers}. "
            "Review the affected rows with the migration owner before retrying. "
            "No comment or answer was deleted or reparented."
        )


def _install_policies(connection: sa.Connection) -> None:
    for name, tenant in _POLICIES.items():
        expression = f"({tenant}) OR ({_MAINTENANCE})"
        for policy in (_GUARD, _ACCESS):
            op.execute(sa.text(f'DROP POLICY IF EXISTS "{policy}" ON public."{name}"'))
        op.execute(
            sa.text(
                f'CREATE POLICY "{_GUARD}" ON public."{name}" AS RESTRICTIVE '
                f"FOR ALL TO PUBLIC USING ({expression}) WITH CHECK ({expression})"
            )
        )
        op.execute(
            sa.text(
                f'CREATE POLICY "{_ACCESS}" ON public."{name}" AS PERMISSIVE '
                "FOR ALL TO PUBLIC USING (true) WITH CHECK (true)"
            )
        )
        # The internal "char" command tag is bytes under asyncpg, text under
        # psycopg2. The explicit cast keeps policy fingerprints driver-independent.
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
            {"name": name},
        ).mappings()
        for row in rows:
            definition = [row[key] for key in ("qual", "check", "permissive", "cmd", "roles")]
            digest = hashlib.sha256(
                json.dumps(definition, separators=(",", ":")).encode()
            ).hexdigest()
            major = int(row["server_version"]) // 10000
            stamp = f"{_VERSION}.pg{major}:{digest}"
            policy = row["polname"]
            # Fixed policy identifiers and a fixed version/major/hex digest only.
            op.execute(sa.text(f'COMMENT ON POLICY "{policy}" ON public."{name}" IS \'{stamp}\''))


def upgrade() -> None:
    connection = op.get_bind()
    _refuse_active(connection)
    _refuse_legacy_corruption(connection)
    unknown = connection.scalar(
        sa.text(
            "SELECT count(*) FROM pg_catalog.pg_policy AS p "
            "JOIN pg_catalog.pg_class AS c ON c.oid = p.polrelid "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relname = ANY(:objects) "
            "AND p.polname NOT IN (:guard, :access)"
        ),
        {"objects": list(_POLICIES), "guard": _GUARD, "access": _ACCESS},
    )
    if unknown:
        raise RuntimeError("Unexpected Tables policies exist; review them before migration")
    _install_policies(connection)


def downgrade() -> None:
    _refuse_active(op.get_bind())
    for name in _POLICIES:
        for policy in (_GUARD, _ACCESS):
            op.execute(sa.text(f'DROP POLICY IF EXISTS "{policy}" ON public."{name}"'))
