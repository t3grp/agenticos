"""Shared Memory task leases: one holder per task, with expiry.

A task is a seeded `task`-typed record; `memory_leases` is the ownership
fact a record cannot be, because ownership must be atomic - the partial
unique index admits exactly one active lease per task record, so two
concurrent claims cannot both win. Leases carry holder, heartbeat,
expiry and run/conversation provenance, end as released, completed,
expired or reassigned, and surface in the change feed through the new
`memory_changes.lease_id`. Existing spaces gain the seeded `task` type
here; new spaces seed it with the other builtin types.

Revision ID: 0527_shared_memory_task_leases
Revises: 0526_merge_shared_memory_phase1
Create Date: 2027-01-01
"""

import json

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0527_shared_memory_task_leases"
down_revision: str = "0526_merge_shared_memory_phase1"
branch_labels: None = None
depends_on: None = None

_TASK_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "detail": {"type": "string"},
        "state": {"type": "string", "enum": ["open", "in_progress", "done", "cancelled"]},
    },
    "required": ["title"],
    "additionalProperties": True,
}


def upgrade() -> None:
    op.create_table(
        "memory_leases",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "space_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memory_spaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "record_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memory_records.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("holder_kind", sa.String(16), nullable=False),
        sa.Column(
            "holder_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "holder_agent_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("agents.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("external_client_id", sa.String(128), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_note", sa.String(500), nullable=True),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("holder_kind IN ('user', 'agent', 'external')", name="holder_kind"),
        sa.CheckConstraint(
            "status IN ('active', 'released', 'completed', 'expired', 'reassigned')",
            name="status",
        ),
        sa.CheckConstraint("expires_at > heartbeat_at", name="expiry_after_heartbeat"),
        sa.CheckConstraint("(status = 'active') = (ended_at IS NULL)", name="ended_matches_status"),
    )
    op.create_index("memory_leases_space_id_idx", "memory_leases", ["space_id"])
    op.create_index("memory_leases_record_id_idx", "memory_leases", ["record_id"])
    op.create_index(
        "uq_memory_lease_active_record",
        "memory_leases",
        ["record_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index(
        "memory_leases_space_status_expiry_idx",
        "memory_leases",
        ["space_id", "status", "expires_at"],
    )
    op.add_column(
        "memory_changes",
        sa.Column(
            "lease_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memory_leases.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    # Seed the task type into spaces created before it existed. A space
    # whose members already defined their own active `task` type keeps it.
    op.execute(
        sa.text(
            """
            INSERT INTO memory_types
                (id, space_id, name, base_kind, json_schema, schema_version,
                 status, builtin, author_kind, created_at)
            SELECT gen_random_uuid(), spaces.id, 'task', 'task-state',
                   CAST(:schema AS jsonb), 1, 'active', true, 'user', now()
            FROM memory_spaces AS spaces
            WHERE NOT EXISTS (
                SELECT 1 FROM memory_types AS types
                WHERE types.space_id = spaces.id
                  AND types.name = 'task'
                  AND types.status <> 'archived'
            )
            """
        ).bindparams(schema=json.dumps(_TASK_SCHEMA))
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM memory_types WHERE name = 'task' AND builtin = true "
        "AND NOT EXISTS (SELECT 1 FROM memory_records "
        "WHERE memory_records.type_id = memory_types.id)"
    )
    op.drop_column("memory_changes", "lease_id")
    op.drop_index("memory_leases_space_status_expiry_idx", table_name="memory_leases")
    op.drop_index("uq_memory_lease_active_record", table_name="memory_leases")
    op.drop_index("memory_leases_record_id_idx", table_name="memory_leases")
    op.drop_index("memory_leases_space_id_idx", table_name="memory_leases")
    op.drop_table("memory_leases")
