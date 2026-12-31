# Shared Memory

Status: **Phase 0 landed as schema + service only** (31 Dec 2026). No routes,
no MCP surface, no UI, and no user-facing page yet — this document is repo-only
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
  `decision`, `preference`, `handoff`, `status`, `claim`.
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

## Phases after 0

1. Internal agent tools + builder bindings + audience-rule integration.
2. Updates feed surfacing, proposals/conflicts in Overview.
3. External MCP server + REST on API-key/OAuth auth, scopes, audit,
   onboarding doc.
4. Sharing UI, cross-org grant management, export/delete, owner console.
5. KB publish bridge + claim promotion; digest option.
