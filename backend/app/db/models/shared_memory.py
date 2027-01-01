"""Shared Memory: spaces, typed records, files, grants and the change feed.

Phase 0 of the Shared Memory design (`docs/design/shared-memory.md`). A
space is owned by a user (personal, bound to one organization) or by an
organization (workspace); agents and external clients are grantees, never
owners. Records and files are append-and-supersede: a correction is a new
row that supersedes the old one, a stale-base write lands as `conflict`,
and an agent/external write into a personal space lands as `proposed`
until the owner confirms it. Every mutation appends one `memory_changes`
row carrying a per-space monotonic `cursor` - the "what changed" feed.

This is additive beside Virtual Tables, knowledge bases and memory claims:
none of those tables is read or written here. A promoted claim links back
through `memory_records.claim_id` rather than copying-and-forking.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin

_ACTOR_KINDS = "'user', 'agent', 'external'"
_RECORD_STATUSES = "'current', 'superseded', 'retracted', 'proposed', 'conflict', 'rejected'"


class MemorySpace(Base, TimestampMixin):
    """One memory space: a user's personal space in an org, or the org workspace."""

    __tablename__ = "memory_spaces"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    owner_kind: Mapped[str] = mapped_column(String(8), nullable=False)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    visibility: Mapped[str] = mapped_column(String(16), nullable=False, default="private")
    retention_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=30, server_default="30"
    )
    # The last change-feed cursor handed out; allocated by an atomic increment
    # in the repository so concurrent writers never share a cursor.
    next_cursor: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )

    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_memory_space_org_id"),
        Index(
            "uq_memory_space_personal",
            "organization_id",
            "owner_user_id",
            unique=True,
            postgresql_where=text("owner_kind = 'user'"),
        ),
        Index(
            "uq_memory_space_workspace",
            "organization_id",
            unique=True,
            postgresql_where=text("owner_kind = 'org'"),
        ),
        CheckConstraint("owner_kind IN ('user', 'org')", name="owner_kind"),
        CheckConstraint(
            "(owner_kind = 'user') = (owner_user_id IS NOT NULL)", name="owner_user_matches_kind"
        ),
        CheckConstraint("visibility IN ('private', 'team', 'org')", name="visibility"),
        CheckConstraint("retention_days >= 1", name="retention_days"),
        CheckConstraint("next_cursor >= 0", name="next_cursor"),
    )

    def __repr__(self) -> str:
        return f"<MemorySpace(org={self.organization_id}, owner_kind={self.owner_kind}, name={self.name})>"


class MemoryType(Base, TimestampMixin):
    """A record type in one space: a name, a base kind and a JSON Schema."""

    __tablename__ = "memory_types"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    space_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("memory_spaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    base_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="custom")
    json_schema: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    builtin: Mapped[bool] = mapped_column(
        nullable=False, default=False, server_default=text("false")
    )
    author_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="user")
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    author_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    external_client_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    __table_args__ = (
        Index(
            "uq_memory_type_space_name",
            "space_id",
            "name",
            unique=True,
            postgresql_where=text("status <> 'archived'"),
        ),
        CheckConstraint(
            "base_kind IN ('event', 'metric', 'note', 'decision', 'preference', "
            "'task-state', 'handoff', 'status', 'claim', 'custom')",
            name="base_kind",
        ),
        CheckConstraint("status IN ('active', 'proposed', 'archived')", name="status"),
        CheckConstraint(f"author_kind IN ({_ACTOR_KINDS})", name="author_kind"),
        CheckConstraint("schema_version >= 1", name="schema_version"),
    )

    def __repr__(self) -> str:
        return f"<MemoryType(space={self.space_id}, name={self.name}, status={self.status})>"


class MemoryRecord(Base, TimestampMixin):
    """One version of a typed record; corrections supersede, never overwrite."""

    __tablename__ = "memory_records"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    space_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("memory_spaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    type_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("memory_types.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    fields: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="current")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    base_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("memory_records.id", ondelete="SET NULL"), nullable=True
    )
    # A promoted memory claim links here; the claim stays authoritative for
    # what the agent learned, this record for what was shared.
    claim_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    confirmed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    author_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    author_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    author_run_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    external_client_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="api")
    source_id: Mapped[str | None] = mapped_column(String(255), nullable=True)

    __table_args__ = (
        Index("memory_records_space_status_idx", "space_id", "status", "created_at"),
        CheckConstraint(f"status IN ({_RECORD_STATUSES})", name="status"),
        CheckConstraint(f"author_kind IN ({_ACTOR_KINDS})", name="author_kind"),
        CheckConstraint("version >= 1", name="version"),
        CheckConstraint("schema_version >= 1", name="schema_version"),
    )

    def __repr__(self) -> str:
        return f"<MemoryRecord(space={self.space_id}, type={self.type_id}, status={self.status}, v={self.version})>"


class MemoryFile(Base, TimestampMixin):
    """One version of a file in a space; text inline, binaries by storage ref."""

    __tablename__ = "memory_files"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    space_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("memory_spaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    path: Mapped[str] = mapped_column(String(512), nullable=False)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False, default="text/markdown")
    size: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    content_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    storage_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="current")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    base_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("memory_files.id", ondelete="SET NULL"), nullable=True
    )
    author_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    author_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    author_run_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    external_client_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="api")
    source_id: Mapped[str | None] = mapped_column(String(255), nullable=True)

    __table_args__ = (
        Index(
            "uq_memory_file_current_path",
            "space_id",
            "path",
            unique=True,
            postgresql_where=text("status = 'current'"),
        ),
        CheckConstraint(f"status IN ({_RECORD_STATUSES})", name="status"),
        CheckConstraint(f"author_kind IN ({_ACTOR_KINDS})", name="author_kind"),
        CheckConstraint("version >= 1", name="version"),
        CheckConstraint("size >= 0", name="size"),
        CheckConstraint(
            "content_text IS NOT NULL OR storage_path IS NOT NULL", name="content_present"
        ),
    )

    def __repr__(self) -> str:
        return f"<MemoryFile(space={self.space_id}, path={self.path}, status={self.status}, v={self.version})>"


class MemoryGrant(Base, TimestampMixin):
    """Who may do what in one space, including cross-org and agent subjects.

    `ResourceGrant` cannot express agent or external subjects, a
    propose-only level, or a subject in another organization, so Shared
    Memory carries its own grant rows rather than widening that table.
    """

    __tablename__ = "memory_grants"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    space_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("memory_spaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    subject_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    subject_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    subject_group_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("groups.id", ondelete="CASCADE"), nullable=True
    )
    subject_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), nullable=True
    )
    subject_organization_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True
    )
    external_client_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    level: Mapped[str] = mapped_column(String(16), nullable=False, default="read")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    granted_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    proposed_by_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    proposed_by_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    proposed_by_external_client_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    __table_args__ = (
        # One live-or-proposed grant per subject per space. The subject id
        # lives in one of five columns, so the index coalesces them; an
        # expired active grant is revoked by the service before a re-grant,
        # because expiry cannot be an index predicate.
        Index(
            "uq_memory_grant_live_subject",
            "space_id",
            "subject_kind",
            text("coalesce(subject_user_id::text, '')"),
            text("coalesce(subject_group_id::text, '')"),
            text("coalesce(subject_agent_id::text, '')"),
            text("coalesce(subject_organization_id::text, '')"),
            text("coalesce(external_client_id, '')"),
            unique=True,
            postgresql_where=text("status IN ('active', 'proposed')"),
        ),
        CheckConstraint(
            "subject_kind IN ('user', 'group', 'agent', 'external', 'org')", name="subject_kind"
        ),
        CheckConstraint("level IN ('read', 'propose', 'write', 'admin')", name="level"),
        CheckConstraint("status IN ('active', 'proposed', 'revoked')", name="status"),
        CheckConstraint(
            "proposed_by_kind IS NULL OR proposed_by_kind IN ('user', 'agent', 'external')",
            name="proposed_by_kind",
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<MemoryGrant(space={self.space_id}, subject={self.subject_kind}, level={self.level})>"
        )


class MemoryLease(Base, TimestampMixin):
    """One holder's claim on one task record, with expiry and heartbeat.

    A task is a `task`-typed record; the lease is the ownership fact a
    record cannot be, because ownership must be atomic: the partial unique
    index admits exactly one `active` lease per record, so two concurrent
    claims cannot both win however they interleave. An expired lease is
    not deleted - it ends as `expired` in the change feed, so a stale
    claim is visible instead of silently accumulating, and the task is
    reclaimable the moment the expiry passes. History rows stay for
    provenance: who held it, from which run and conversation, and how it
    ended (`released`, `completed`, `expired` or `reassigned`).
    """

    __tablename__ = "memory_leases"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    space_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("memory_spaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    record_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("memory_records.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    holder_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    holder_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    holder_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    external_client_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Provenance of the claim (or the latest heartbeat): the run and
    # conversation that hold the task, so a stuck lease names its owner.
    run_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)

    __table_args__ = (
        Index(
            "uq_memory_lease_active_record",
            "record_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        Index("memory_leases_space_status_expiry_idx", "space_id", "status", "expires_at"),
        CheckConstraint(f"holder_kind IN ({_ACTOR_KINDS})", name="holder_kind"),
        CheckConstraint(
            "status IN ('active', 'released', 'completed', 'expired', 'reassigned')",
            name="status",
        ),
        CheckConstraint("expires_at > heartbeat_at", name="expiry_after_heartbeat"),
        CheckConstraint("(status = 'active') = (ended_at IS NULL)", name="ended_matches_status"),
    )

    def __repr__(self) -> str:
        return f"<MemoryLease(record={self.record_id}, holder={self.holder_kind}, status={self.status})>"


class MemoryChange(Base):
    """One append-only change-feed entry, ordered by its per-space cursor."""

    __tablename__ = "memory_changes"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    space_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("memory_spaces.id", ondelete="CASCADE"), nullable=False
    )
    cursor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kind: Mapped[str] = mapped_column(String(48), nullable=False)
    record_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("memory_records.id", ondelete="SET NULL"), nullable=True
    )
    file_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("memory_files.id", ondelete="SET NULL"), nullable=True
    )
    type_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("memory_types.id", ondelete="SET NULL"), nullable=True
    )
    grant_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("memory_grants.id", ondelete="SET NULL"), nullable=True
    )
    lease_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("memory_leases.id", ondelete="SET NULL"), nullable=True
    )
    actor_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    actor_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    external_client_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    actor_run_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    summary: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()"), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("space_id", "cursor", name="uq_memory_change_space_cursor"),
        Index("memory_changes_space_cursor_idx", "space_id", "cursor"),
        CheckConstraint("cursor >= 1", name="cursor"),
        CheckConstraint(f"actor_kind IN ({_ACTOR_KINDS})", name="actor_kind"),
    )

    def __repr__(self) -> str:
        return f"<MemoryChange(space={self.space_id}, cursor={self.cursor}, kind={self.kind})>"
