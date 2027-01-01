# Shared Memory

Status: **Phase 0 landed as schema + service; Phase 1 adds the internal
agent tools and builder bindings** (31 Dec 2026). No routes, no MCP
surface, and no user-facing page yet — this document is repo-only
English until a published page exists, at which point it owes Polish, German
and Spanish like every published page.

## What it is

Shared Memory is the continuity layer beside the knowledge base: typed
records, files and a per-space change feed, owned by a user or an
organization, that internal agents (Phase 1) and external agents over MCP/REST
(Phase 3) will read and write through one grant-checked service
(`app/services/shared_memory.py`). The knowledge base stays the document/RAG
engine; memory claims stay the internal learned-fact store; context stays
human-authored standing knowledge. Nothing existing moves or is rewritten.

Virtual Tables already provide org-scoped typed records with schema versions,
revisions and API-key access, and Shared Memory reuses those patterns
(JSONB fields, immutable schema version on the record, revision-checked
writes). It exists separately because Virtual Tables have no personal
org-bound spaces, no propose/conflict/supersede flow, no per-space change
cursor, and no cross-org grants. `ResourceGrant` cannot express agent or
external subjects, a propose-only level, or a subject in another
organization, so grants live in the dedicated `memory_grants` table.

## Decisions (approved 31 Dec 2026)

- Personal spaces are **org-bound**: one per user per organization, created
  lazily. The workspace space is one per organization, also lazy.
- Agent/external writes are **direct in the workspace, proposed in a personal
  space**; the owner approves or rejects. Sharing is likewise proposed by
  non-admins and approved by the owner/admin.
- **Members create types directly; agents propose them.** Seeded types:
  `decision`, `preference`, `handoff`, `status`, `claim`, `task`.
- **Cross-org sharing is in v1**: a grant may name a user, group, agent,
  external client or organization outside the space's organization; an
  org-subject cross-org grant expires after 90 days unless named otherwise.
- **Device/personal data is out of v1** (no calendar, location or health
  ingestion).
- Owner is always a user or the organization — never an agent. Corrections
  append-and-supersede; a stale `base_version` lands as `conflict`; deletes
  by agents are retract tombstones. Credential-shaped values are blocked on
  write (`app/core/redaction.py::holds_credential`). Mutations and shares are
  audited through `record_audit`; reads are not — the change feed is the
  read-side trail.

## Tables

`memory_spaces`, `memory_types`, `memory_records`, `memory_files`,
`memory_grants`, `memory_changes` (migration `0523_shared_memory`, chained
onto `0522_merge_t3_v11350`). Records validate against their type's JSON
Schema on write and carry provenance (author kind/id/run, source, observed
and confirmed stamps, `claim_id` link for promoted claims). Every mutation
appends one `memory_changes` row with a per-space monotonic cursor allocated
atomically, which is what `list_changes(since_cursor)` polls.

## Phase 1 (internal tools)

The `shared_memory` capability binds an agent to the workspace space
(default `read`) and the audience user's personal space (default `off`),
each at `off | read | write | write+propose-share`. Tools:
`memory_catalog`, `memory_updates(since_cursor)`, `memory_query`,
`memory_record`, `memory_read_file` / `memory_write_file`, and
`memory_share` (propose only, always approval-gated). The binding level is
a ceiling intersected with the run audience's rights in the service —
never the publisher's. Personal memory resolves only when its owner is
the sole listener (no room, no shared transcript; #788/#1470); an
anonymous run reaches workspace memory only through an explicit agent
grant; event-triggered runs read but do not write. Nothing is injected
into instructions: results are tool results labelled with provenance
(agent, run, conversation — on the row, in the feed, and in audit).
Migration `0524_shared_memory_phase1` adds that provenance to files and
changes, plus a partial unique index for one live-or-proposed grant per
subject per space. An updates checkpoint is the pair (space id, cursor):
a checkpoint naming another space, or a cursor ahead of the space's
head, returns an explicit `resync_required` state after the read check
instead of an empty page that would silently skip changes. A binding names a space kind, not an arbitrary or
cross-org space; a Builder space picker waits for the sharing UI.

## Task leases (fleet operations, 1 Jan 2027)

Work another agent might pick up is a `task` record claimed under a lease
(`memory_leases`, migration `0528_shared_memory_task_leases`, which also
seeds the `task` type into existing spaces). The lease is a dedicated
table rather than record fields because ownership must be atomic: a
partial unique index admits exactly one active lease per task, so two
concurrent claims cannot both win and the loser is refused naming the
holder. A lease carries holder (user, agent or external client),
heartbeat, expiry (30 seconds to a day, 900 by default) and run/
conversation provenance. Only the holder heartbeats; an expired lease
cannot be revived - it ends as `expired` in the change feed and the task
is reclaimable at once. The lease follows the task lineage: a
superseding version cannot be claimed or reassigned while an earlier
version's lease is live, so correcting a task never creates a second
holder. The holder is the agent (or user/external client); the lease id
is the fencing token a later run of the same agent must be handed to
heartbeat or release, and provenance names the run that last did. Expiry surfaces on the next claim on that task,
on an explicit sweep, or when a writer polls `list_changes`; read-only
polls never mutate. Release ends a lease as `released` or `completed`
(holder or admin); reassignment is explicit and admin/owner-only, ending
the old lease as `reassigned` in the same transaction - an agent binding
is capped below admin, so a running agent claims for itself but never
reassigns another's work. A lease is a direct write: in a personal space
only the owner can hold one, because a proposed claim is not ownership.
Heartbeats append no feed or audit row (a fleet heartbeating every minute
would drown both); claim, expiry, release, completion and reassignment
are fed and audited like every other mutation. Agent tools:
`memory_leases`, `memory_claim_task`, `memory_heartbeat`,
`memory_release`. No board UI, routine fleet admin or approval-policy
dial yet - those are later slices.

## Phases after 1

2. Updates feed surfacing, proposals/conflicts in Overview.
3. External MCP server + REST on API-key/OAuth auth, scopes, audit,
   onboarding doc.
4. Sharing UI, cross-org grant management, export/delete, owner console.
5. KB publish bridge + claim promotion; digest option.
