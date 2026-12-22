# SAP Business One read connection: design and first slice

**Status: design plus inert policy scaffold. Nothing can connect to SAP.**
No route, capability, catalog entry, executor or network call is added.
A saved configuration cannot be created through the product yet, and the
policy module refuses every read while `enabled` is `False` (its default).

**Issue:** #326. **Related:** #217 (capability discovery), #288 (private
MCP rollout; its proxy and rollout-note follow-ups landed in #404, merged
2026-12-12, so this design composes with the merged connect-time allowlist
rather than depending on unmerged code).

## Problem

An organization needs a narrow, org-scoped bridge for SAP Business One
Service Layer reads. The custom MCP connection form accepts an MCP
endpoint, not a Service Layer URL, and the existing SAP draft workflow is
mock-only. Reviewed third-party SAP MCP servers (see #326) expose direct
database/SQL access, raw OData, generic queries or writes — too broad to
adopt unchanged. The answer is a minimal, fixed-scope adapter, not a
general SAP client.

## Decisions proposed for review

| Area | Proposed decision |
|---|---|
| Scope | Organization connection, bound only to the intended agent(s) through the existing spec/connection binding; never personal. |
| Destination | Fixed server configuration (origin, company database). Never a model argument, tool argument or per-call override. |
| Tool surface | Predefined GET queries only, each with required field selection fixed in code and a small hard row cap. No arbitrary URL, OData filter, SQL or write. |
| First query | `business_partners_count` only: returns a count, no partner fields. Each further query is a separate code-reviewed allowlist entry. |
| Session | `Login`/`Logout` are the only POSTs; `Logout` runs in a `finally` path, including on error and cancellation. |
| TLS | Normal validation stays on. The approved certificate SHA-256 fingerprint is pinned and checked on every connection/reconnect, failing closed **before** authentication on mismatch. No global TLS weakening, no self-signed opt-in flag. |
| Credential custody | Vault only (`app/core/vault.py`), referenced by secret id, sealed to the organization. The value never appears in tool arguments, command text, environment assignments, headers we log, Git, or audit entries. |
| Egress / SSRF | Outbound access restricted to the single approved host/port, through the existing pinned-HTTP and allowlist machinery (`app/core/pinned_http.py`, `app/core/sanitize.py`); redirects not followed to a different origin. A private host needs its exact `MCP_ALLOWED_HOSTS` / `OUTBOUND_PRIVATE_ALLOWLIST` entry at connect time, per #288/#404 — no grandfathering. |
| Approval | Reads in the allowlist are `readOnlyHint: true` equivalents under the existing binding policy (`.claude/skills/mcp-connections/SKILL.md`); there is no write to approve. Enabling a connection is an operator action gated below, not a model action. |
| Audit / logs | Audit query name, outcome and row count only (`audit_fields`). Never log full SAP responses, record fields, the host, the company, or any credential material. |
| Mock workflow | Mock-only order intake and all SAP writes stay unchanged. No automatic live intake. |

## What exists already (verified on `t3`, 2026-12-12)

- No SAP code exists in `backend/app`, `frontend/src` or `docs` — this is
  greenfield, so nothing here extends a partial SAP client.
- Reviewed read-only actions: `backend/app/services/app_connections/_catalog.py`
  (`ComposioAction.read_only`, default `True`) is the policy shape copied:
  the allowlist is product policy, not a provider hint.
- Credential sealed with its origin: `backend/app/core/odoo_credential.py`
  (frozen, `extra="forbid"`, bare-HTTPS-origin validation) is the config
  shape copied, minus the secret value — SAP holds a vault reference only.
- MCP catalog: `backend/app/services/mcp_catalog.py` +
  `app/core/catalog/mcp_servers.json`. Deliberately **not** used in this
  slice: a catalog entry would invite pasting a Service Layer URL into an
  MCP form, which cannot work and would look enabled.
- Vault, pinned HTTP, outbound allowlist and audit:
  `backend/app/core/vault.py`, `pinned_http.py`, `sanitize.py`,
  `audit.py`. The executor slice must reuse these, not add parallel paths.

## This slice

- `backend/app/services/sap_b1_policy.py` — pure policy, no I/O:
  `SapB1ConnectionConfig` (bare HTTPS origin, company shape, normalized
  SHA-256 fingerprint, vault secret id, `enabled=False` default, extra
  fields refused so no credential can be stored), the one-entry query
  allowlist, `authorize_read` (disabled/unknown/over-cap refusals),
  `authorize_session_action` (Login/Logout only) and `audit_fields`.
- `backend/tests/test_sap_b1_policy.py` — offline tests pinning every
  refusal above. Placeholder host/company only; no live data.
- Coverage/type gate lists in `backend/pyproject.toml` gain the module in
  both lists, per the gate contract in `AGENTS.md`.

Inert-by-default evidence: no import of the module exists outside its
test, it opens no socket and resolves no secret, and `authorize_read`
refuses while `enabled` is `False`.

## Later slices (each separately reviewed)

1. **Executor with offline mocks.** Service Layer client behind the
   policy: fingerprint pin check before `Login`, session cookie held only
   in memory for the call, `Logout` in `finally`, pinned/allowlisted
   egress, response size and row caps enforced on the wire, redacted
   errors. Mock coverage for allowed calls, limits, pin failure, rejected
   methods/targets and log redaction. Verify the exact count-query shape
   against vendor documentation before coding it; do not guess the URL.
2. **Connection storage and binding.** Org-scoped row referencing the
   vault secret, `mcp:manage`-equivalent gate, agent binding, setup UI
   that collects origin/company/fingerprint and the credential through
   the vault flow — never through chat or a plain config field.
3. **Bounded live verification.** One `business_partners_count` call
   returning only a count, after every gate below is confirmed.

## Gates before any live call (Lead / security decisions)

- [ ] D-2, vendor-consent, least-privilege SAP user and egress gates
      confirmed (named in #326; owners to be assigned by the Lead).
- [ ] Independent auth/security review of the executor slice.
- [ ] Who may enable a connection, and whether enabling needs a second
      approver.
- [ ] Fingerprint rotation procedure when the SAP certificate changes,
      and who approves the new pin.
- [ ] Whether the count query's row cap and any future query's field list
      are acceptable to the data owner.
- [ ] Audit retention for SAP reads under the existing audit policy.
- [ ] No production deploy without the release gates / advisor
      checkpoint named in #326.

## Out of scope

SAP writes of any kind; generic OData/SQL; direct database access;
automatic live order intake; enabling anything for a specific
organization; real hosts, companies or credentials anywhere in this
repository.
