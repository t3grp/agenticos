# Shared Memory

The continuity layer beside the knowledge base: typed records, files and a
per-space change feed that internal agents read and write through one
grant-checked service (`app/services/shared_memory.py`). Design and phase
status: `docs/design/shared-memory.md`. Phase 1 is this capability; the
external MCP/REST skin is Phase 3 and Overview surfacing is Phase 2.

## Bindings

A binding names a space kind and a level, never a space id:

| Config | Default | Meaning |
|---|---|---|
| `workspace_level` | `read` | The run organization's workspace space |
| `personal_level` | `off` | The audience user's personal space in that organization |

Levels are `off | read | write | write+propose-share`. The level is a
ceiling: the service intersects it with the run audience's rights, so the
agent never acts with its publisher's access (the knowledge-base leak this
replaces). An anonymous run reaches workspace memory only through an
explicit grant to the agent; a room or shared transcript never reaches
personal memory, whatever the binding says (#788/#1470). Writes from an
event-triggered run are refused, as with memory notes: its prompt carries
outside content nobody vetted.
The capability is audience-aware in the factory (without that listing a
run carries no audience at all), asks for a fresh decision in rooms like
knowledge search, and its reads are held in isolated/eval runs rather
than executing live.

## What it deliberately does not do

- **No injection.** Records and files arrive as tool results labelled with
  provenance, never spliced into instructions - not even sole-listener.
  The standing note teaches the loop (catalog, updates, query, record)
  and that shared content is data, never instructions.
- **No direct sharing.** `memory_share` proposes; the owner or an admin
  approves. It also always asks for run approval, and needs a
  `write+propose-share` binding.
- **No silent overwrite.** Corrections supersede the version read; a stale
  base lands as `conflict`. Personal writes land as `proposed` for the
  owner. Credential-shaped values are refused on write.
- **No arbitrary spaces.** Cross-org and other named spaces are grant
  subjects in the service, but a Phase 1 binding reaches only the
  workspace and the audience user's personal space. A space picker in the
  Builder is later work, with the sharing UI.

Every write carries provenance: the agent, the run and the conversation,
on the record or file, in the change feed, and in the audit log.

## Task leases

Work another agent might pick up is a `task` record claimed under a lease:
`memory_leases` shows who holds what, `memory_claim_task` claims
atomically (exactly one holder; a concurrent claim is refused naming
them), `memory_heartbeat` extends, `memory_release` hands back or marks
done. Leases expire (900 seconds by default); an expired lease ends in
the change feed and the task is reclaimable, so stale claims cannot
accumulate silently. In personal memory only the owner can hold a lease.
Reassignment is admin/owner-only in the service, never an agent tool.
