"""Shared Memory service: grant-checked spaces, records, files and the feed.

Phase 0 was schema + service only; Phase 1 puts the internal agent
tools over this same layer, and the external MCP/REST skin (Phase 3)
will too, so every authorization decision lives here, not in a skin.

Decisions carried from the approved design (§13): personal spaces are
org-bound; agent/external writes are direct in the workspace and proposed
in a personal space; members create types directly and agents propose
them; cross-org grants are in v1; device/personal data is out. Mutations
and shares are audited through `record_audit`; reads are not (the change
feed is the read-side trail, and auditing every feed poll would drown the
privileged-action log). Credential-shaped values are blocked on write via
`app.core.redaction.holds_credential`.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.exceptions import (
    AlreadyExistsError,
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.core.redaction import holds_credential
from app.db.models.shared_memory import (
    MemoryChange,
    MemoryFile,
    MemoryGrant,
    MemoryLease,
    MemoryRecord,
    MemorySpace,
    MemoryType,
)
from app.repositories import member as member_repo
from app.repositories import shared_memory as repo

ActorKind = Literal["user", "agent", "external"]
Level = Literal["read", "propose", "write", "admin"]
BindingCap = Literal["read", "write", "propose-share"]
"""What one agent binding allows, before the run audience narrows it further.

`propose-share` is write plus proposing a share; no binding is admin, so an
agent can never approve its own proposal or grant access directly.
"""

_LEVEL_RANK: dict[str, int] = {"read": 1, "propose": 2, "write": 3, "admin": 4}
_CAP_RANK: dict[str, int] = {"read": 1, "write": 3, "propose-share": 3}
_RANK_LEVEL: dict[int, str] = {rank: level for level, rank in _LEVEL_RANK.items()}
_TYPE_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_BASE_KINDS = {
    "event",
    "metric",
    "note",
    "decision",
    "preference",
    "task-state",
    "handoff",
    "status",
    "claim",
    "custom",
}
_CROSS_ORG_GRANT_DAYS = 90
# Lease lifetimes: long enough to heartbeat through real work, short
# enough that a dead holder's task comes back the same day.
LEASE_TTL_DEFAULT_SECONDS = 900
LEASE_TTL_MIN_SECONDS = 30
LEASE_TTL_MAX_SECONDS = 86_400


def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": True,
    }


SEEDED_TYPES: dict[str, tuple[str, dict[str, Any]]] = {
    "decision": (
        "decision",
        _schema(
            {
                "question": {"type": "string"},
                "choice": {"type": "string"},
                "rationale": {"type": "string"},
                "decided_by": {"type": "string"},
            },
            ["question", "choice"],
        ),
    ),
    "preference": (
        "preference",
        _schema(
            {
                "key": {"type": "string"},
                "value": {},
                "scope": {"type": "string"},
                "confirmed_by": {"type": "string"},
            },
            ["key", "value"],
        ),
    ),
    "handoff": (
        "handoff",
        _schema(
            {
                "from": {"type": "string"},
                "to": {"type": "string"},
                "state": {"type": "string"},
                "files": {"type": "array", "items": {"type": "string"}},
            },
            ["from", "to", "state"],
        ),
    ),
    "status": (
        "status",
        _schema(
            {
                "subject": {"type": "string"},
                "state": {"type": "string"},
                "detail": {"type": "string"},
            },
            ["subject", "state"],
        ),
    ),
    "task": (
        "task-state",
        _schema(
            {
                "title": {"type": "string"},
                "detail": {"type": "string"},
                "state": {
                    "type": "string",
                    "enum": ["open", "in_progress", "done", "cancelled"],
                },
            },
            ["title"],
        ),
    ),
    "claim": (
        "claim",
        _schema(
            {
                "statement": {"type": "string"},
                "kind": {"type": "string"},
                "claim_id": {"type": "string"},
            },
            ["statement"],
        ),
    ),
}


@dataclass(frozen=True)
class MemoryActor:
    """Who is acting: a user, an internal agent, or an external client.

    `organization_id` is the actor's home organization context; it is what
    an `org`-subject grant matches, and it never by itself grants access
    to another organization's space.
    """

    kind: ActorKind
    user_id: UUID | None = None
    agent_id: UUID | None = None
    external_client_id: str | None = None
    organization_id: UUID | None = None
    run_id: UUID | None = None
    conversation_id: UUID | None = None
    binding_cap: BindingCap | None = None
    """The binding's ceiling for an internal agent run; `None` is uncapped
    direct service use (Phase 0 callers, a future owner console)."""
    audience_user_id: UUID | None = None
    """Who will hear this run, resolved server-side - never the publisher
    standing in for an unidentified visitor, and never model-supplied."""
    audience_sole_listener: bool = False
    """Whether the audience user is the only listener (no room, no shared
    transcript). Personal memory is reachable only then (#788/#1470)."""

    def __post_init__(self) -> None:
        if self.kind == "user" and self.user_id is None:
            raise ValidationError(message="A user actor needs a user id")
        if self.kind == "agent" and self.agent_id is None:
            raise ValidationError(message="An agent actor needs an agent id")
        if self.kind == "external" and not self.external_client_id:
            raise ValidationError(message="An external actor needs a client id")

    @property
    def author_fields(self) -> dict[str, Any]:
        return {
            "author_kind": self.kind,
            "author_user_id": self.user_id if self.kind == "user" else None,
            "author_agent_id": self.agent_id if self.kind == "agent" else None,
            "external_client_id": self.external_client_id if self.kind == "external" else None,
        }


def _fields_text(fields: dict[str, Any]) -> str:
    import json

    return json.dumps(fields, default=str).casefold()


class SharedMemoryService:
    """Grant-checked Shared Memory operations over one database session."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    # -- spaces -----------------------------------------------------------

    async def ensure_personal_space(self, *, organization_id: UUID, user_id: UUID) -> MemorySpace:
        """The user's org-bound personal space, created lazily with seeded types."""
        await self._require_membership(organization_id=organization_id, user_id=user_id)
        existing = await repo.get_personal_space(
            self.db, organization_id=organization_id, user_id=user_id
        )
        if existing is not None:
            return existing
        space = await repo.create_space(
            self.db,
            organization_id=organization_id,
            owner_kind="user",
            owner_user_id=user_id,
            name="Personal memory",
            visibility="private",
        )
        await self._seed_types(space, MemoryActor(kind="user", user_id=user_id))
        await self._change(space, MemoryActor(kind="user", user_id=user_id), "space.created")
        await self._audit(
            MemoryActor(kind="user", user_id=user_id), space, "memory.space_created", space.id
        )
        return space

    async def ensure_workspace_space(
        self, *, organization_id: UUID, actor: MemoryActor
    ) -> MemorySpace:
        """The organization's workspace space, created lazily with seeded types."""
        if actor.kind != "user" or actor.user_id is None:
            raise AuthorizationError(message="Only a member can create the workspace space")
        await self._require_membership(organization_id=organization_id, user_id=actor.user_id)
        existing = await repo.get_workspace_space(self.db, organization_id=organization_id)
        if existing is not None:
            return existing
        space = await repo.create_space(
            self.db,
            organization_id=organization_id,
            owner_kind="org",
            owner_user_id=None,
            name="Workspace memory",
            visibility="team",
        )
        await self._seed_types(space, actor)
        await self._change(space, actor, "space.created")
        await self._audit(actor, space, "memory.space_created", space.id)
        return space

    async def get_space(self, actor: MemoryActor, space_id: UUID) -> MemorySpace:
        space = await self._space(space_id)
        await self._require(actor, space, "read")
        return space

    async def bound_space(
        self,
        actor: MemoryActor,
        *,
        organization_id: UUID,
        space_kind: Literal["workspace", "personal"],
    ) -> MemorySpace:
        """The space one binding names, created lazily where the run may.

        A binding names a kind, never a space id the model could widen: the
        organization's workspace, or the audience user's own personal space
        in that organization. Personal resolves only for its owner alone
        with the agent; workspace creation needs a member audience, so an
        anonymous run cannot mint a space - it can only use one an explicit
        agent grant already reaches.
        """
        if space_kind == "personal":
            if actor.audience_user_id is None or not actor.audience_sole_listener:
                raise AuthorizationError(
                    message="Personal memory is reachable only when its owner is the only listener"
                )
            return await self.ensure_personal_space(
                organization_id=organization_id, user_id=actor.audience_user_id
            )
        existing = await repo.get_workspace_space(self.db, organization_id=organization_id)
        if existing is not None:
            return existing
        if actor.audience_user_id is None:
            raise AuthorizationError(
                message="Workspace memory has not been created for this organization yet"
            )
        return await self.ensure_workspace_space(
            organization_id=organization_id,
            actor=MemoryActor(kind="user", user_id=actor.audience_user_id),
        )

    async def effective_level(self, actor: MemoryActor, space_id: UUID) -> str | None:
        """The level this actor effectively holds in a space, cap included."""
        return await self._level(actor, await self._space(space_id))

    # -- types ------------------------------------------------------------

    async def list_types(self, actor: MemoryActor, space_id: UUID) -> list[MemoryType]:
        space = await self._space(space_id)
        level = await self._require(actor, space, "read")
        types = await repo.list_types(self.db, space_id=space.id)
        if _LEVEL_RANK[level] >= _LEVEL_RANK["admin"]:
            return types
        return [t for t in types if t.status == "active" or self._authored(actor, t)]

    async def create_type(
        self,
        actor: MemoryActor,
        space_id: UUID,
        *,
        name: str,
        base_kind: str = "custom",
        json_schema: dict[str, Any] | None = None,
    ) -> MemoryType:
        """Members create types directly; agents and external clients propose."""
        space = await self._space(space_id)
        level = await self._require(actor, space, "propose")
        if not _TYPE_NAME.fullmatch(name):
            raise ValidationError(
                message="A type name is lowercase letters, digits, '-' or '_'",
                details={"name": name},
            )
        if base_kind not in _BASE_KINDS:
            raise ValidationError(message="Unknown base kind", details={"base_kind": base_kind})
        schema = json_schema if json_schema is not None else _schema({}, [])
        self._check_schema(schema)
        self._refuse_secrets({"name": name, "json_schema": schema})
        if await repo.get_type_by_name(self.db, space_id=space.id, name=name) is not None:
            raise AlreadyExistsError(
                message="A type with this name already exists in the space",
                details={"name": name},
            )
        direct = actor.kind == "user" and _LEVEL_RANK[level] >= _LEVEL_RANK["write"]
        memory_type = await repo.create_type(
            self.db,
            space_id=space.id,
            name=name,
            base_kind=base_kind,
            json_schema=schema,
            status="active" if direct else "proposed",
            **actor.author_fields,
        )
        kind = "type.created" if direct else "type.proposed"
        await self._change(space, actor, kind, type_id=memory_type.id, summary=f"{kind}: {name}")
        await self._audit(actor, space, f"memory.{kind}", memory_type.id)
        return memory_type

    async def approve_type(self, actor: MemoryActor, type_id: UUID) -> MemoryType:
        memory_type = await self._type(type_id)
        space = await self._space(memory_type.space_id)
        await self._require(actor, space, "admin")
        if memory_type.status != "proposed":
            raise ConflictError(message="Only a proposed type can be approved")
        memory_type.status = "active"
        await repo.flush(self.db)
        await self._change(
            space,
            actor,
            "type.approved",
            type_id=memory_type.id,
            summary=f"type.approved: {memory_type.name}",
        )
        await self._audit(actor, space, "memory.type_approved", memory_type.id)
        return memory_type

    async def archive_type(self, actor: MemoryActor, type_id: UUID) -> MemoryType:
        memory_type = await self._type(type_id)
        space = await self._space(memory_type.space_id)
        await self._require(actor, space, "admin")
        if memory_type.status == "archived":
            raise ConflictError(message="The type is already archived")
        memory_type.status = "archived"
        await repo.flush(self.db)
        await self._change(
            space,
            actor,
            "type.archived",
            type_id=memory_type.id,
            summary=f"type.archived: {memory_type.name}",
        )
        await self._audit(actor, space, "memory.type_archived", memory_type.id)
        return memory_type

    # -- records ----------------------------------------------------------

    async def write_record(
        self,
        actor: MemoryActor,
        space_id: UUID,
        *,
        type_name: str,
        fields: dict[str, Any],
        supersedes_id: UUID | None = None,
        base_version: int | None = None,
        summary: str | None = None,
        source_kind: str = "api",
        source_id: str | None = None,
        claim_id: UUID | None = None,
        effective_from: datetime | None = None,
        effective_to: datetime | None = None,
        observed_at: datetime | None = None,
    ) -> MemoryRecord:
        """Append a record, supersede one, propose one, or land a conflict.

        A superseding write must name the `base_version` it read; a stale
        base lands as a `conflict` row beside the current one, never as a
        silent overwrite. Non-owner writes into a personal space land as
        `proposed` whatever their grant level.
        """
        space = await self._space(space_id)
        level = await self._require(actor, space, "propose")
        if source_id is None and actor.conversation_id is not None:
            source_kind, source_id = "conversation", str(actor.conversation_id)
        memory_type = await repo.get_type_by_name(self.db, space_id=space.id, name=type_name)
        if memory_type is None or memory_type.status != "active":
            raise NotFoundError(
                message="No active type with this name in the space",
                details={"type_name": type_name},
            )
        self._validate_fields(memory_type, fields)
        self._refuse_secrets({"fields": fields, "summary": summary, "source_id": source_id})
        target: MemoryRecord | None = None
        status = "current"
        version = 1
        if supersedes_id is not None:
            target = await self._record_in_space(space, supersedes_id)
            await self._lock_lineage(target)
            await repo.refresh(self.db, target)
            if target.type_id != memory_type.id:
                raise ValidationError(message="A record can only supersede its own type")
            if base_version is None:
                raise ValidationError(
                    message="A superseding write must name the base_version it read"
                )
            version = target.version + 1
            if target.status != "current" or base_version != target.version:
                status = "conflict"
        if status == "current" and not self._writes_directly(actor, space, level):
            status = "proposed"
        record = await repo.create_record(
            self.db,
            space_id=space.id,
            type_id=memory_type.id,
            schema_version=memory_type.schema_version,
            fields=fields,
            status=status,
            version=version,
            base_version=base_version,
            supersedes_id=supersedes_id,
            claim_id=claim_id,
            effective_from=effective_from,
            effective_to=effective_to,
            observed_at=observed_at,
            confirmed_at=datetime.now(UTC) if status == "current" else None,
            confirmed_by_user_id=actor.user_id if status == "current" else None,
            author_run_id=actor.run_id,
            source_kind=source_kind,
            source_id=source_id,
            **actor.author_fields,
        )
        if status == "current" and target is not None:
            target.status = "superseded"
            await repo.flush(self.db)
        kind = {
            "current": "record.superseded" if target is not None else "record.created",
            "proposed": "record.proposed",
            "conflict": "record.conflict",
        }[status]
        await self._change(
            space,
            actor,
            kind,
            record_id=record.id,
            type_id=memory_type.id,
            summary=summary or f"{kind}: {type_name} v{version}",
        )
        await self._audit(actor, space, f"memory.{kind}", record.id)
        return record

    async def get_record(self, actor: MemoryActor, record_id: UUID) -> MemoryRecord:
        record = await repo.get_record(self.db, record_id)
        if record is None:
            raise NotFoundError(message="Record not found", details={"record_id": record_id})
        space = await self._space(record.space_id)
        level = await self._require(actor, space, "read")
        if record.status in ("proposed", "conflict") and not (
            _LEVEL_RANK[level] >= _LEVEL_RANK["admin"] or self._authored(actor, record)
        ):
            raise NotFoundError(message="Record not found", details={"record_id": record_id})
        return record

    async def list_records(
        self,
        actor: MemoryActor,
        space_id: UUID,
        *,
        type_name: str | None = None,
        include_pending: bool = False,
        limit: int = 100,
    ) -> list[MemoryRecord]:
        space = await self._space(space_id)
        level = await self._require(actor, space, "read")
        type_id: UUID | None = None
        if type_name is not None:
            memory_type = await repo.get_type_by_name(self.db, space_id=space.id, name=type_name)
            if memory_type is None:
                raise NotFoundError(
                    message="No type with this name in the space",
                    details={"type_name": type_name},
                )
            type_id = memory_type.id
        statuses: tuple[str, ...] = ("current",)
        if include_pending and _LEVEL_RANK[level] >= _LEVEL_RANK["admin"]:
            statuses = ("current", "proposed", "conflict")
        return await repo.list_records(
            self.db,
            space_id=space.id,
            statuses=statuses,
            type_id=type_id,
            limit=max(1, min(limit, 500)),
        )

    async def query_records(
        self,
        actor: MemoryActor,
        space_id: UUID,
        *,
        type_name: str | None = None,
        text: str | None = None,
        limit: int = 20,
    ) -> list[MemoryRecord]:
        """Current records, optionally of one type and containing `text`.

        The text match is a case-insensitive substring over the record's
        fields as JSON - deliberately simple until a retrieval index earns
        its place; it can only narrow what `list_records` already allows.
        """
        space = await self._space(space_id)
        await self._require(actor, space, "read")
        type_id: UUID | None = None
        if type_name is not None:
            memory_type = await repo.get_type_by_name(self.db, space_id=space.id, name=type_name)
            if memory_type is None:
                raise NotFoundError(
                    message="No type with this name in the space",
                    details={"type_name": type_name},
                )
            type_id = memory_type.id
        # Newest first, by change-feed cursor: a query answers "what is
        # current", and the oldest records are the least likely to be true.
        records = await repo.list_records(
            self.db,
            space_id=space.id,
            statuses=("current",),
            type_id=type_id,
            limit=500 if text else max(1, min(limit, 100)),
            newest_first=True,
        )
        if text:
            needle = text.casefold()
            records = [record for record in records if needle in _fields_text(record.fields)]
        return records[: max(1, min(limit, 100))]

    async def approve_record(self, actor: MemoryActor, record_id: UUID) -> MemoryRecord:
        record = await repo.get_record(self.db, record_id)
        if record is None:
            raise NotFoundError(message="Record not found", details={"record_id": record_id})
        space = await self._space(record.space_id)
        await self._require(actor, space, "admin")
        if record.status not in ("proposed", "conflict"):
            raise ConflictError(message="Only a proposed or conflicted record can be approved")
        if record.supersedes_id is not None:
            target = await self._record_in_space(space, record.supersedes_id)
            await self._lock_lineage(target)
            await repo.refresh(self.db, target)
            if target.status != "current":
                raise ConflictError(
                    message="The record this would supersede is no longer current; "
                    "write a fresh version against the current head"
                )
            target.status = "superseded"
        record.status = "current"
        record.confirmed_at = datetime.now(UTC)
        record.confirmed_by_user_id = actor.user_id
        await repo.flush(self.db)
        await self._change(
            space,
            actor,
            "record.approved",
            record_id=record.id,
            type_id=record.type_id,
            summary=f"record.approved: v{record.version}",
        )
        await self._audit(actor, space, "memory.record_approved", record.id)
        return record

    async def reject_record(self, actor: MemoryActor, record_id: UUID) -> MemoryRecord:
        record = await repo.get_record(self.db, record_id)
        if record is None:
            raise NotFoundError(message="Record not found", details={"record_id": record_id})
        space = await self._space(record.space_id)
        await self._require(actor, space, "admin")
        if record.status not in ("proposed", "conflict"):
            raise ConflictError(message="Only a proposed or conflicted record can be rejected")
        record.status = "rejected"
        await repo.flush(self.db)
        await self._change(
            space,
            actor,
            "record.rejected",
            record_id=record.id,
            type_id=record.type_id,
            summary=f"record.rejected: v{record.version}",
        )
        await self._audit(actor, space, "memory.record_rejected", record.id)
        return record

    async def retract_record(self, actor: MemoryActor, record_id: UUID) -> MemoryRecord:
        """Tombstone a record; hard delete stays an owner/retention concern."""
        record = await repo.get_record(self.db, record_id)
        if record is None:
            raise NotFoundError(message="Record not found", details={"record_id": record_id})
        space = await self._space(record.space_id)
        await self._require(actor, space, "write")
        if record.status not in ("current", "proposed", "conflict"):
            raise ConflictError(message="Only a live record can be retracted")
        record.status = "retracted"
        await repo.flush(self.db)
        await self._change(
            space,
            actor,
            "record.retracted",
            record_id=record.id,
            type_id=record.type_id,
            summary=f"record.retracted: v{record.version}",
        )
        await self._audit(actor, space, "memory.record_retracted", record.id)
        return record

    # -- task leases ------------------------------------------------------

    async def claim_task(
        self,
        actor: MemoryActor,
        space_id: UUID,
        record_id: UUID,
        *,
        ttl_seconds: int = LEASE_TTL_DEFAULT_SECONDS,
        note: str | None = None,
    ) -> MemoryLease:
        """Claim one task record under a lease; exactly one holder wins.

        The claim is atomic at the database: a partial unique index admits
        one active lease per task, so a concurrent claim conflicts naming
        the holder instead of silently sharing the work. A lease is a
        direct write - in a personal space only the owner can hold one,
        because a proposed claim is not ownership - and an expired lease
        on the task is ended (and fed) before the claim is tried, so the
        task is reclaimable the moment its expiry passes.
        """
        space = await self._space(space_id)
        level = await self._require(actor, space, "write")
        self._require_direct(actor, space, level)
        self._check_ttl(ttl_seconds)
        self._refuse_secrets({"note": note})
        record = await self._record_in_space(space, record_id)
        await self._lock_lineage(record)
        await repo.refresh(self.db, record)
        record = await self._task_record(space, record_id)
        await self._require_no_ancestor_lease(space, actor, record)
        await self._sweep_expired(space, actor, record_id=record.id)
        now = datetime.now(UTC)
        lease = await repo.try_create_lease(
            self.db,
            space_id=space.id,
            record_id=record.id,
            status="active",
            heartbeat_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
            run_id=actor.run_id,
            conversation_id=actor.conversation_id,
            **self._holder_fields(actor),
        )
        if lease is None:
            holder = await repo.get_active_lease(self.db, record_id=record.id)
            raise ConflictError(
                message="This task is already claimed; heartbeat, release or "
                "expiry must end that lease before another claim can win",
                details={
                    "record_id": str(record.id),
                    "lease_id": str(holder.id) if holder else None,
                    "holder_kind": holder.holder_kind if holder else None,
                    "holder_user_id": str(holder.holder_user_id)
                    if holder and holder.holder_user_id
                    else None,
                    "holder_agent_id": str(holder.holder_agent_id)
                    if holder and holder.holder_agent_id
                    else None,
                    "expires_at": holder.expires_at.isoformat() if holder else None,
                },
            )
        await self._change(
            space,
            actor,
            "lease.claimed",
            record_id=record.id,
            lease_id=lease.id,
            summary=note or f"lease.claimed: {record.fields.get('title', record.id)}",
        )
        await self._audit(actor, space, "memory.lease_claimed", lease.id)
        return lease

    async def heartbeat_lease(
        self,
        actor: MemoryActor,
        lease_id: UUID,
        *,
        ttl_seconds: int = LEASE_TTL_DEFAULT_SECONDS,
    ) -> MemoryLease:
        """Extend the holder's lease; only the holder may heartbeat it.

        Heartbeats deliberately append no change-feed or audit row - a
        fleet heartbeating every minute would drown both - the lease row's
        `heartbeat_at`, run and conversation are the trail. An expired
        lease cannot be revived by heartbeat: it is ended and fed, and
        the task must be claimed again, possibly by somebody else.
        """
        lease = await self._lease(lease_id)
        space = await self._space(lease.space_id)
        level = await self._require(actor, space, "write")
        self._require_direct(actor, space, level)
        self._check_ttl(ttl_seconds)
        if not self._is_holder(actor, lease):
            raise AuthorizationError(message="Only the lease holder may heartbeat it")
        await self._require_live(space, actor, lease)
        now = datetime.now(UTC)
        lease.heartbeat_at = now
        lease.expires_at = now + timedelta(seconds=ttl_seconds)
        lease.run_id = actor.run_id
        lease.conversation_id = actor.conversation_id
        await repo.flush(self.db)
        return lease

    async def release_lease(
        self,
        actor: MemoryActor,
        lease_id: UUID,
        *,
        outcome: Literal["released", "completed"] = "released",
        note: str | None = None,
    ) -> MemoryLease:
        """End a lease as released or completed, by its holder or an admin."""
        if outcome not in ("released", "completed"):
            raise ValidationError(
                message="A lease ends as released or completed", details={"outcome": outcome}
            )
        self._refuse_secrets({"note": note})
        lease = await self._lease(lease_id)
        space = await self._space(lease.space_id)
        level = await self._require(actor, space, "write")
        self._require_direct(actor, space, level)
        if not self._is_holder(actor, lease) and _LEVEL_RANK[level] < _LEVEL_RANK["admin"]:
            raise AuthorizationError(
                message="Only the lease holder or a space admin may end this lease"
            )
        await self._require_live(space, actor, lease)
        lease.status = outcome
        lease.ended_at = datetime.now(UTC)
        lease.end_note = note
        await repo.flush(self.db)
        kind = f"lease.{outcome}"
        await self._change(
            space,
            actor,
            kind,
            record_id=lease.record_id,
            lease_id=lease.id,
            summary=note or f"{kind}: {lease.record_id}",
        )
        await self._audit(actor, space, f"memory.{kind.replace('.', '_')}", lease.id)
        return lease

    async def reassign_task(
        self,
        actor: MemoryActor,
        space_id: UUID,
        record_id: UUID,
        *,
        holder_kind: ActorKind,
        holder_user_id: UUID | None = None,
        holder_agent_id: UUID | None = None,
        external_client_id: str | None = None,
        ttl_seconds: int = LEASE_TTL_DEFAULT_SECONDS,
        note: str | None = None,
    ) -> MemoryLease:
        """Hand a task to a named holder; admins and the owner only.

        Delegation is explicit, never a side effect of a claim: the old
        lease ends as `reassigned` in the feed and the new holder's lease
        starts in the same transaction. With no live lease this assigns
        an unclaimed task. An agent binding is capped below admin, so a
        running agent can claim for itself but never reassign another's
        work.
        """
        space = await self._space(space_id)
        level = await self._require(actor, space, "admin")
        self._require_direct(actor, space, level)
        self._check_ttl(ttl_seconds)
        self._refuse_secrets({"note": note, "external_client_id": external_client_id})
        holders: dict[str, Any] = {
            "user": holder_user_id,
            "agent": holder_agent_id,
            "external": external_client_id,
        }
        if holder_kind not in holders or not holders[holder_kind]:
            raise ValidationError(
                message="A lease names exactly the holder its kind requires",
                details={"holder_kind": holder_kind},
            )
        if sum(1 for value in holders.values() if value) != 1:
            raise ValidationError(message="A lease names one holder, not several")
        if holder_user_id is not None and not await repo.user_exists(self.db, holder_user_id):
            raise NotFoundError(message="Holder user not found")
        if holder_agent_id is not None and not await repo.agent_exists(self.db, holder_agent_id):
            raise NotFoundError(message="Holder agent not found")
        record = await self._record_in_space(space, record_id)
        await self._lock_lineage(record)
        await repo.refresh(self.db, record)
        record = await self._task_record(space, record_id)
        await self._require_no_ancestor_lease(space, actor, record)
        await self._sweep_expired(space, actor, record_id=record.id)
        previous = await repo.get_active_lease(self.db, record_id=record.id, for_update=True)
        now = datetime.now(UTC)
        if previous is not None:
            previous.status = "reassigned"
            previous.ended_at = now
            previous.end_note = note
            await repo.flush(self.db)
        lease = await repo.try_create_lease(
            self.db,
            space_id=space.id,
            record_id=record.id,
            holder_kind=holder_kind,
            holder_user_id=holder_user_id,
            holder_agent_id=holder_agent_id,
            external_client_id=external_client_id,
            status="active",
            heartbeat_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
            run_id=actor.run_id,
            conversation_id=actor.conversation_id,
        )
        if lease is None:
            raise ConflictError(
                message="A concurrent claim took this task first; reassign again "
                "against the lease that won"
            )
        kind = "lease.reassigned" if previous is not None else "lease.assigned"
        await self._change(
            space,
            actor,
            kind,
            record_id=record.id,
            lease_id=lease.id,
            summary=note or f"{kind}: {record.fields.get('title', record.id)} to {holder_kind}",
        )
        await self._audit(actor, space, f"memory.{kind.replace('.', '_')}", lease.id)
        return lease

    async def expire_leases(self, actor: MemoryActor, space_id: UUID) -> list[MemoryLease]:
        """End every lease in the space past its expiry, feeding each one."""
        space = await self._space(space_id)
        level = await self._require(actor, space, "write")
        self._require_direct(actor, space, level)
        return await self._sweep_expired(space, actor)

    async def list_leases(
        self,
        actor: MemoryActor,
        space_id: UUID,
        *,
        include_ended: bool = False,
        limit: int = 100,
    ) -> list[MemoryLease]:
        """Who holds what in the space, soonest expiry first."""
        space = await self._space(space_id)
        await self._require(actor, space, "read")
        statuses: tuple[str, ...] = (
            ("active", "released", "completed", "expired", "reassigned")
            if include_ended
            else ("active",)
        )
        return await repo.list_leases(
            self.db, space_id=space.id, statuses=statuses, limit=max(1, min(limit, 500))
        )

    # -- files ------------------------------------------------------------

    async def write_file(
        self,
        actor: MemoryActor,
        space_id: UUID,
        *,
        path: str,
        content_text: str | None = None,
        storage_path: str | None = None,
        content_type: str = "text/markdown",
        size: int | None = None,
        base_version: int | None = None,
        summary: str | None = None,
    ) -> MemoryFile:
        space = await self._space(space_id)
        level = await self._require(actor, space, "propose")
        if not path or path.startswith("/") or ".." in path.split("/"):
            raise ValidationError(message="A file path is relative and stays in the space")
        if (content_text is None) == (storage_path is None):
            raise ValidationError(
                message="A file carries inline text or a storage reference, not both or neither"
            )
        self._refuse_secrets({"path": path, "content_text": content_text, "summary": summary})
        current = await repo.get_current_file(self.db, space_id=space.id, path=path)
        status = "current"
        version = 1
        if current is not None:
            if base_version is None:
                raise ValidationError(message="Rewriting a file must name the base_version it read")
            version = current.version + 1
            if base_version != current.version:
                status = "conflict"
        if status == "current" and not self._writes_directly(actor, space, level):
            status = "proposed"
        if status == "current" and current is not None:
            # Before the insert: the partial unique index allows one current
            # row per path, so the old head must leave `current` first.
            current.status = "superseded"
            await repo.flush(self.db)
        memory_file = await repo.create_file(
            self.db,
            space_id=space.id,
            path=path,
            content_type=content_type,
            size=size if size is not None else len((content_text or "").encode("utf-8")),
            content_text=content_text,
            storage_path=storage_path,
            status=status,
            version=version,
            base_version=base_version,
            supersedes_id=current.id if current is not None else None,
            author_run_id=actor.run_id,
            source_kind="conversation" if actor.conversation_id is not None else "api",
            source_id=str(actor.conversation_id) if actor.conversation_id is not None else None,
            **actor.author_fields,
        )
        kind = {
            "current": "file.written",
            "proposed": "file.proposed",
            "conflict": "file.conflict",
        }[status]
        await self._change(
            space,
            actor,
            kind,
            file_id=memory_file.id,
            summary=summary or f"{kind}: {path} v{version}",
        )
        await self._audit(actor, space, f"memory.{kind}", memory_file.id)
        return memory_file

    async def read_file(self, actor: MemoryActor, space_id: UUID, *, path: str) -> MemoryFile:
        space = await self._space(space_id)
        await self._require(actor, space, "read")
        memory_file = await repo.get_current_file(self.db, space_id=space.id, path=path)
        if memory_file is None:
            raise NotFoundError(message="File not found", details={"path": path})
        return memory_file

    async def list_files(
        self, actor: MemoryActor, space_id: UUID, *, include_pending: bool = False, limit: int = 100
    ) -> list[MemoryFile]:
        space = await self._space(space_id)
        level = await self._require(actor, space, "read")
        statuses: tuple[str, ...] = ("current",)
        if include_pending and _LEVEL_RANK[level] >= _LEVEL_RANK["admin"]:
            statuses = ("current", "proposed", "conflict")
        return await repo.list_files(
            self.db, space_id=space.id, statuses=statuses, limit=max(1, min(limit, 500))
        )

    async def approve_file(self, actor: MemoryActor, file_id: UUID) -> MemoryFile:
        memory_file = await self._file(file_id)
        space = await self._space(memory_file.space_id)
        await self._require(actor, space, "admin")
        if memory_file.status not in ("proposed", "conflict"):
            raise ConflictError(message="Only a proposed or conflicted file can be approved")
        if memory_file.supersedes_id is not None:
            target = await self._file(memory_file.supersedes_id)
            if target.status != "current":
                raise ConflictError(
                    message="The file this would supersede is no longer current; "
                    "write a fresh version against the current head"
                )
            target.status = "superseded"
            await repo.flush(self.db)
        memory_file.status = "current"
        await repo.flush(self.db)
        await self._change(
            space,
            actor,
            "file.approved",
            file_id=memory_file.id,
            summary=f"file.approved: {memory_file.path} v{memory_file.version}",
        )
        await self._audit(actor, space, "memory.file_approved", memory_file.id)
        return memory_file

    async def reject_file(self, actor: MemoryActor, file_id: UUID) -> MemoryFile:
        memory_file = await self._file(file_id)
        space = await self._space(memory_file.space_id)
        await self._require(actor, space, "admin")
        if memory_file.status not in ("proposed", "conflict"):
            raise ConflictError(message="Only a proposed or conflicted file can be rejected")
        memory_file.status = "rejected"
        await repo.flush(self.db)
        await self._change(
            space,
            actor,
            "file.rejected",
            file_id=memory_file.id,
            summary=f"file.rejected: {memory_file.path} v{memory_file.version}",
        )
        await self._audit(actor, space, "memory.file_rejected", memory_file.id)
        return memory_file

    async def retract_file(self, actor: MemoryActor, file_id: UUID) -> MemoryFile:
        memory_file = await self._file(file_id)
        space = await self._space(memory_file.space_id)
        await self._require(actor, space, "write")
        if memory_file.status not in ("current", "proposed", "conflict"):
            raise ConflictError(message="Only a live file can be retracted")
        memory_file.status = "retracted"
        await repo.flush(self.db)
        await self._change(
            space,
            actor,
            "file.retracted",
            file_id=memory_file.id,
            summary=f"file.retracted: {memory_file.path} v{memory_file.version}",
        )
        await self._audit(actor, space, "memory.file_retracted", memory_file.id)
        return memory_file

    # -- grants -----------------------------------------------------------

    async def grant_access(
        self,
        actor: MemoryActor,
        space_id: UUID,
        *,
        subject_kind: str,
        subject_user_id: UUID | None = None,
        subject_group_id: UUID | None = None,
        subject_agent_id: UUID | None = None,
        subject_organization_id: UUID | None = None,
        external_client_id: str | None = None,
        level: Level = "read",
        expires_at: datetime | None = None,
    ) -> MemoryGrant:
        """Share a space; non-admins with propose access propose the share.

        A subject in another organization is the cross-org share: allowed,
        read-only by default at the caller's choice of `level`, and
        expiring after 90 days unless the owner names another expiry.
        """
        space = await self._space(space_id)
        actor_level = await self._require(actor, space, "propose")
        if actor.binding_cap is not None and actor.binding_cap != "propose-share":
            raise AuthorizationError(
                message="This binding may not propose a share; that needs a "
                "write+propose-share binding"
            )
        subjects = {
            "user": subject_user_id,
            "group": subject_group_id,
            "agent": subject_agent_id,
            "org": subject_organization_id,
            "external": external_client_id,
        }
        if subject_kind not in subjects or not subjects[subject_kind]:
            raise ValidationError(
                message="A grant names exactly the subject its kind requires",
                details={"subject_kind": subject_kind},
            )
        if sum(1 for value in subjects.values() if value) != 1:
            raise ValidationError(message="A grant names one subject, not several")
        if level not in _LEVEL_RANK:
            raise ValidationError(message="Unknown grant level", details={"level": level})
        for grant in await repo.list_all_grants(self.db, space_id=space.id):
            if not (
                grant.subject_kind == subject_kind
                and grant.subject_user_id == subject_user_id
                and grant.subject_group_id == subject_group_id
                and grant.subject_agent_id == subject_agent_id
                and grant.subject_organization_id == subject_organization_id
                and grant.external_client_id == external_client_id
            ):
                continue
            if grant.status == "proposed" or repo.grant_is_live(grant):
                raise AlreadyExistsError(
                    message="This subject already holds a live or proposed grant on the space"
                )
            if grant.status == "active":
                # Expired: revoke before re-granting so the partial unique
                # index (which cannot predicate on expiry) admits the row.
                grant.status = "revoked"
                await repo.flush(self.db)
        cross_org = (
            subject_organization_id is not None and subject_organization_id != space.organization_id
        )
        if cross_org and expires_at is None:
            expires_at = datetime.now(UTC) + timedelta(days=_CROSS_ORG_GRANT_DAYS)
        direct = _LEVEL_RANK[actor_level] >= _LEVEL_RANK["admin"]
        grant = await repo.create_grant(
            self.db,
            space_id=space.id,
            subject_kind=subject_kind,
            subject_user_id=subject_user_id,
            subject_group_id=subject_group_id,
            subject_agent_id=subject_agent_id,
            subject_organization_id=subject_organization_id,
            external_client_id=external_client_id,
            level=level,
            status="active" if direct else "proposed",
            expires_at=expires_at,
            granted_by_user_id=actor.user_id if direct else None,
            proposed_by_kind=None if direct else actor.kind,
            proposed_by_agent_id=actor.agent_id if not direct and actor.kind == "agent" else None,
            proposed_by_external_client_id=(
                actor.external_client_id if not direct and actor.kind == "external" else None
            ),
        )
        kind = "share.granted" if direct else "share.proposed"
        await self._change(
            space,
            actor,
            kind,
            grant_id=grant.id,
            summary=f"{kind}: {subject_kind} {level}",
        )
        await self._audit(actor, space, f"memory.{kind}", grant.id)
        return grant

    async def approve_grant(self, actor: MemoryActor, grant_id: UUID) -> MemoryGrant:
        grant = await self._grant(grant_id)
        space = await self._space(grant.space_id)
        await self._require(actor, space, "admin")
        if grant.status != "proposed":
            raise ConflictError(message="Only a proposed share can be approved")
        grant.status = "active"
        grant.granted_by_user_id = actor.user_id
        await repo.flush(self.db)
        await self._change(
            space,
            actor,
            "share.approved",
            grant_id=grant.id,
            summary=f"share.approved: {grant.subject_kind} {grant.level}",
        )
        await self._audit(actor, space, "memory.share_approved", grant.id)
        return grant

    async def revoke_grant(self, actor: MemoryActor, grant_id: UUID) -> MemoryGrant:
        grant = await self._grant(grant_id)
        space = await self._space(grant.space_id)
        await self._require(actor, space, "admin")
        if grant.status == "revoked":
            raise ConflictError(message="The grant is already revoked")
        grant.status = "revoked"
        await repo.flush(self.db)
        await self._change(
            space,
            actor,
            "share.revoked",
            grant_id=grant.id,
            summary=f"share.revoked: {grant.subject_kind} {grant.level}",
        )
        await self._audit(actor, space, "memory.share_revoked", grant.id)
        return grant

    async def list_grants(self, actor: MemoryActor, space_id: UUID) -> list[MemoryGrant]:
        """Live and proposed grants for the admin; revoked history stays out."""
        space = await self._space(space_id)
        await self._require(actor, space, "admin")
        grants = await repo.list_all_grants(self.db, space_id=space.id)
        return [grant for grant in grants if grant.status != "revoked"]

    # -- change feed ------------------------------------------------------

    async def list_changes(
        self,
        actor: MemoryActor,
        space_id: UUID,
        *,
        since_cursor: int = 0,
        limit: int = 100,
        checkpoint_space_id: UUID | None = None,
        require_checkpoint: bool = False,
    ) -> tuple[list[MemoryChange], int]:
        """Changes after `since_cursor` and the cursor to poll from next.

        A cursor is only meaningful for the space that issued it, so a
        persisted checkpoint binds the pair: when `checkpoint_space_id`
        names a different space, or the cursor is ahead of this space's
        head, the poll is refused as a resync rather than silently
        returning an empty page that skips changes. The read check runs
        first, so a caller without access learns nothing from the refusal.
        """
        space = await self._space(space_id)
        level = await self._require(actor, space, "read")
        if require_checkpoint and since_cursor > 0 and checkpoint_space_id is None:
            raise ValidationError(
                message="A cursor without its space id cannot be trusted; "
                "resync this space from cursor 0 and persist the pair",
                details={
                    "resync_required": True,
                    "reason": "checkpoint_missing",
                    "space_id": str(space.id),
                    "head_cursor": space.next_cursor,
                },
            )
        if checkpoint_space_id is not None and checkpoint_space_id != space.id:
            raise ValidationError(
                message="That checkpoint belongs to a different memory space; "
                "resync this space from cursor 0",
                details={
                    "resync_required": True,
                    "reason": "wrong_space",
                    "space_id": str(space.id),
                    "head_cursor": space.next_cursor,
                },
            )
        if since_cursor > space.next_cursor:
            raise ValidationError(
                message="That cursor is not one this space issued; resync this space from cursor 0",
                details={
                    "resync_required": True,
                    "reason": "cursor_ahead",
                    "space_id": str(space.id),
                    "head_cursor": space.next_cursor,
                },
            )
        if _LEVEL_RANK[level] >= _LEVEL_RANK["write"] and self._writes_directly(
            actor, space, level
        ):
            # A writer polling the feed also surfaces expiries: an expired
            # lease ends here, in the feed, instead of waiting for a claim
            # on that one task to notice. Read-only polls never mutate.
            await self._sweep_expired(space, actor)
        changes = await repo.list_changes(
            self.db,
            space_id=space.id,
            since_cursor=max(0, since_cursor),
            limit=max(1, min(limit, 500)),
        )
        next_cursor = changes[-1].cursor if changes else max(0, since_cursor)
        return changes, next_cursor

    # -- internals --------------------------------------------------------

    async def _lease(self, lease_id: UUID) -> MemoryLease:
        lease = await repo.get_lease(self.db, lease_id)
        if lease is None:
            raise NotFoundError(message="Lease not found", details={"lease_id": lease_id})
        return lease

    async def _task_record(self, space: MemorySpace, record_id: UUID) -> MemoryRecord:
        record = await self._record_in_space(space, record_id)
        memory_type = await repo.get_type(self.db, record.type_id)
        if memory_type is None or memory_type.name != "task" or memory_type.status != "active":
            raise ValidationError(
                message="Only a current record of the seeded task type can be claimed"
            )
        if record.status != "current":
            raise ConflictError(message="Only a current task record can be claimed")
        return record

    async def _lock_lineage(self, record: MemoryRecord) -> None:
        """Lock the root of this record's supersede lineage.

        Claim, reassign, supersession and approval all take this lock
        before reading current status or inserting a lease, in the same
        order, so a claim and a supersession of the same task serialize:
        whichever commits second re-reads the other's result instead of
        producing two active leases on two versions of one task. The
        root never changes - supersedes links are immutable - so every
        version of a task locks the same row.
        """
        root = record
        while root.supersedes_id is not None:
            parent = await repo.get_record(self.db, root.supersedes_id)
            if parent is None:
                break
            root = parent
        await repo.lock_record(self.db, root.id)

    async def _require_no_ancestor_lease(
        self, space: MemorySpace, actor: MemoryActor, record: MemoryRecord
    ) -> None:
        """Refuse when an earlier version of this task is still leased.

        Corrections supersede a task with a new record id, so the unique
        index alone would let a successor be claimed while the version it
        replaced is still held - two holders for one task. The lease
        follows the lineage: it must end (or expire) before any successor
        can be claimed or reassigned.
        """
        ancestor_id = record.supersedes_id
        while ancestor_id is not None:
            await self._sweep_expired(space, actor, record_id=ancestor_id)
            holder = await repo.get_active_lease(self.db, record_id=ancestor_id)
            if holder is not None:
                raise ConflictError(
                    message="An earlier version of this task is still claimed; "
                    "that lease must end before its successor can be held",
                    details={
                        "record_id": str(record.id),
                        "leased_record_id": str(ancestor_id),
                        "lease_id": str(holder.id),
                        "holder_kind": holder.holder_kind,
                        "expires_at": holder.expires_at.isoformat(),
                    },
                )
            ancestor = await repo.get_record(self.db, ancestor_id)
            ancestor_id = ancestor.supersedes_id if ancestor is not None else None

    @staticmethod
    def _check_ttl(ttl_seconds: int) -> None:
        if not LEASE_TTL_MIN_SECONDS <= ttl_seconds <= LEASE_TTL_MAX_SECONDS:
            raise ValidationError(
                message=f"A lease lasts {LEASE_TTL_MIN_SECONDS} to "
                f"{LEASE_TTL_MAX_SECONDS} seconds; heartbeat to keep it",
                details={"ttl_seconds": ttl_seconds},
            )

    @staticmethod
    def _require_direct(actor: MemoryActor, space: MemorySpace, level: str) -> None:
        if not SharedMemoryService._writes_directly(actor, space, level):
            raise AuthorizationError(
                message="A lease is a direct write, and this actor only proposes "
                "in this space; a proposed claim is not ownership"
            )

    @staticmethod
    def _holder_fields(actor: MemoryActor) -> dict[str, Any]:
        return {
            "holder_kind": actor.kind,
            "holder_user_id": actor.user_id if actor.kind == "user" else None,
            "holder_agent_id": actor.agent_id if actor.kind == "agent" else None,
            "external_client_id": actor.external_client_id if actor.kind == "external" else None,
        }

    @staticmethod
    def _is_holder(actor: MemoryActor, lease: MemoryLease) -> bool:
        return (
            lease.holder_kind == actor.kind
            and lease.holder_user_id == (actor.user_id if actor.kind == "user" else None)
            and lease.holder_agent_id == (actor.agent_id if actor.kind == "agent" else None)
            and lease.external_client_id
            == (actor.external_client_id if actor.kind == "external" else None)
        )

    async def _require_live(
        self, space: MemorySpace, actor: MemoryActor, lease: MemoryLease
    ) -> None:
        if lease.status != "active":
            raise ConflictError(
                message=f"This lease already ended as {lease.status}",
                details={"lease_id": str(lease.id), "status": lease.status},
            )
        if lease.expires_at <= datetime.now(UTC):
            await self._sweep_expired(space, actor, record_id=lease.record_id)
            raise ConflictError(
                message="This lease expired; the task is reclaimable and must be claimed again",
                details={"lease_id": str(lease.id), "status": "expired"},
            )

    async def _sweep_expired(
        self, space: MemorySpace, actor: MemoryActor, *, record_id: UUID | None = None
    ) -> list[MemoryLease]:
        expired = await repo.expire_stale_leases(
            self.db, space_id=space.id, now=datetime.now(UTC), record_id=record_id
        )
        for lease in expired:
            await self._change(
                space,
                actor,
                "lease.expired",
                record_id=lease.record_id,
                lease_id=lease.id,
                summary=f"lease.expired: {lease.holder_kind} lease on {lease.record_id}",
            )
            await self._audit(actor, space, "memory.lease_expired", lease.id)
        return expired

    async def _require_membership(self, *, organization_id: UUID, user_id: UUID) -> None:
        member = await member_repo.get(self.db, organization_id=organization_id, user_id=user_id)
        if member is None:
            raise AuthorizationError(
                message="Personal and workspace memory live inside an organization "
                "the user belongs to"
            )

    async def _space(self, space_id: UUID) -> MemorySpace:
        space = await repo.get_space(self.db, space_id)
        if space is None:
            raise NotFoundError(message="Memory space not found", details={"space_id": space_id})
        return space

    async def _type(self, type_id: UUID) -> MemoryType:
        memory_type = await repo.get_type(self.db, type_id)
        if memory_type is None:
            raise NotFoundError(message="Memory type not found", details={"type_id": type_id})
        return memory_type

    async def _file(self, file_id: UUID) -> MemoryFile:
        memory_file = await repo.get_file(self.db, file_id)
        if memory_file is None:
            raise NotFoundError(message="Memory file not found", details={"file_id": file_id})
        return memory_file

    async def _grant(self, grant_id: UUID) -> MemoryGrant:
        grant = await repo.get_grant(self.db, grant_id)
        if grant is None:
            raise NotFoundError(message="Memory grant not found", details={"grant_id": grant_id})
        return grant

    async def _record_in_space(self, space: MemorySpace, record_id: UUID) -> MemoryRecord:
        record = await repo.get_record(self.db, record_id)
        if record is None or record.space_id != space.id:
            raise NotFoundError(message="Record not found", details={"record_id": record_id})
        return record

    async def _level(self, actor: MemoryActor, space: MemorySpace) -> str | None:
        """The actor's level: grants and membership, narrowed by any binding cap.

        An internal agent run (a binding cap is set) acts with its binding
        level intersected with the run audience's rights, never the
        publisher's: the audience member's workspace rights, or an explicit
        grant to this agent. A personal space is narrower still - only its
        owner, alone with the agent, reaches it through a binding, whatever
        grants exist, so personal memory is never read aloud to a room or a
        shared transcript (#788/#1470). An anonymous run reaches workspace
        memory only through an explicit agent grant, not an org grant.
        """
        if (
            actor.kind == "user"
            and space.owner_kind == "user"
            and space.owner_user_id == actor.user_id
        ):
            return "admin"
        if actor.binding_cap is not None and space.owner_kind == "user":
            if (
                not actor.audience_sole_listener
                or actor.audience_user_id is None
                or actor.audience_user_id != space.owner_user_id
            ):
                return None
            return _RANK_LEVEL[min(_CAP_RANK[actor.binding_cap], _LEVEL_RANK["admin"])]
        best: str | None = None
        group_ids: set[UUID] = set()
        if actor.kind == "user" and actor.user_id is not None:
            group_ids = await repo.user_group_ids(self.db, user_id=actor.user_id)
        for grant in await repo.list_grants(self.db, space_id=space.id):
            if not repo.grant_is_live(grant):
                continue
            matches = (
                (grant.subject_kind == "user" and grant.subject_user_id == actor.user_id)
                or (grant.subject_kind == "group" and grant.subject_group_id in group_ids)
                or (
                    grant.subject_kind == "agent"
                    and actor.agent_id is not None
                    and grant.subject_agent_id == actor.agent_id
                )
                or (
                    grant.subject_kind == "external"
                    and grant.external_client_id == actor.external_client_id
                    and actor.external_client_id is not None
                )
                or (
                    grant.subject_kind == "org"
                    and grant.subject_organization_id == actor.organization_id
                    and actor.organization_id is not None
                    and not (actor.binding_cap is not None and actor.audience_user_id is None)
                )
            )
            if matches and (best is None or _LEVEL_RANK[grant.level] > _LEVEL_RANK[best]):
                best = grant.level
        member_user_id = actor.user_id if actor.kind == "user" else actor.audience_user_id
        if member_user_id is not None and actor.kind in ("user", "agent"):
            member = await member_repo.get(
                self.db, organization_id=space.organization_id, user_id=member_user_id
            )
            if member is not None:
                if space.owner_kind == "org":
                    # Org owners/admins administer the workspace space; other
                    # members write directly (design D2). Through a binding
                    # this is the audience's right, capped below.
                    member_level = "admin" if member.role in ("owner", "admin") else "write"
                elif actor.kind == "user":
                    member_level = "read" if space.visibility in ("team", "org") else None
                else:
                    member_level = None
                if member_level is not None and (
                    best is None or _LEVEL_RANK[member_level] > _LEVEL_RANK[best]
                ):
                    best = member_level
        if best is not None and actor.binding_cap is not None:
            best = _RANK_LEVEL[min(_LEVEL_RANK[best], _CAP_RANK[actor.binding_cap])]
        return best

    async def _require(self, actor: MemoryActor, space: MemorySpace, minimum: Level) -> str:
        level = await self._level(actor, space)
        if level is None or _LEVEL_RANK[level] < _LEVEL_RANK[minimum]:
            raise AuthorizationError(
                message="This actor holds no grant that allows that in this memory space",
                details={"space_id": space.id, "required": minimum},
            )
        return level

    @staticmethod
    def _writes_directly(actor: MemoryActor, space: MemorySpace, level: str) -> bool:
        if _LEVEL_RANK[level] < _LEVEL_RANK["write"]:
            return False
        if space.owner_kind == "user":
            return actor.kind == "user" and space.owner_user_id == actor.user_id
        return True

    @staticmethod
    def _authored(actor: MemoryActor, row: MemoryType | MemoryRecord) -> bool:
        return (
            row.author_kind == actor.kind
            and row.author_user_id == (actor.user_id if actor.kind == "user" else None)
            and row.author_agent_id == (actor.agent_id if actor.kind == "agent" else None)
            and row.external_client_id
            == (actor.external_client_id if actor.kind == "external" else None)
        )

    async def _seed_types(self, space: MemorySpace, actor: MemoryActor) -> None:
        for name, (base_kind, schema) in SEEDED_TYPES.items():
            await repo.create_type(
                self.db,
                space_id=space.id,
                name=name,
                base_kind=base_kind,
                json_schema=schema,
                status="active",
                builtin=True,
                **actor.author_fields,
            )

    @staticmethod
    def _check_schema(schema: dict[str, Any]) -> None:
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            raise ValidationError(
                message="The type's JSON Schema is not valid",
                details={"error": exc.message},
            ) from exc

    @staticmethod
    def _validate_fields(memory_type: MemoryType, fields: dict[str, Any]) -> None:
        validator = Draft202012Validator(memory_type.json_schema)
        errors = sorted(validator.iter_errors(fields), key=lambda error: list(error.path))
        if errors:
            raise ValidationError(
                message="The record does not match the type's schema",
                details={
                    "fields": [
                        {
                            "field": ".".join(str(p) for p in error.path) or "$",
                            "message": error.message,
                        }
                        for error in errors
                    ]
                },
            )

    @staticmethod
    def _refuse_secrets(value: Any) -> None:
        if holds_credential(value):
            raise ValidationError(
                message="Shared Memory never stores credential-shaped values; "
                "remove the secret and write again"
            )

    async def _change(
        self,
        space: MemorySpace,
        actor: MemoryActor,
        kind: str,
        *,
        record_id: UUID | None = None,
        file_id: UUID | None = None,
        type_id: UUID | None = None,
        grant_id: UUID | None = None,
        lease_id: UUID | None = None,
        summary: str | None = None,
    ) -> MemoryChange:
        text = (summary or kind)[:500]
        self._refuse_secrets(text)
        cursor = await repo.allocate_cursor(self.db, space_id=space.id)
        return await repo.create_change(
            self.db,
            space_id=space.id,
            cursor=cursor,
            kind=kind,
            record_id=record_id,
            file_id=file_id,
            type_id=type_id,
            grant_id=grant_id,
            lease_id=lease_id,
            actor_kind=actor.kind,
            actor_user_id=actor.user_id if actor.kind == "user" else None,
            actor_agent_id=actor.agent_id if actor.kind == "agent" else None,
            external_client_id=actor.external_client_id if actor.kind == "external" else None,
            actor_run_id=actor.run_id,
            conversation_id=actor.conversation_id,
            summary=text,
        )

    async def _audit(
        self, actor: MemoryActor, space: MemorySpace, action: str, target_id: UUID
    ) -> None:
        await record_audit(
            self.db,
            actor_user_id=actor.user_id if actor.kind == "user" else None,
            action=action,
            organization_id=space.organization_id,
            target_type="memory_space",
            target_id=str(space.id),
            details={
                "actor_kind": actor.kind,
                "actor_agent_id": str(actor.agent_id) if actor.agent_id else None,
                "external_client_id": actor.external_client_id,
                "run_id": str(actor.run_id) if actor.run_id else None,
                "conversation_id": str(actor.conversation_id) if actor.conversation_id else None,
                "binding_cap": actor.binding_cap,
                "subject_id": str(target_id),
            },
        )


__all__ = [
    "LEASE_TTL_DEFAULT_SECONDS",
    "LEASE_TTL_MAX_SECONDS",
    "LEASE_TTL_MIN_SECONDS",
    "SEEDED_TYPES",
    "BindingCap",
    "MemoryActor",
    "SharedMemoryService",
]
