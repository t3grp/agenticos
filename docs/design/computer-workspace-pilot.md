# Computer Workspace pilot — runbook

Status: **code merged, not deployed.** The capability ships off; nothing
runs on Cloudflare until an operator does the steps below. Approved scope
(Sherman, 2 Jan 2027): T3 organization only, no credentials or logins, no
purchasing, approval-gated exec, egress allowlist default-deny, Shared
Memory stays the source of truth, workspace disposable.

## What was built

- `workers/computer-workspace/` — sidecar Worker (TypeScript) on
  `@cloudflare/computer` 0.11.6 (pinned, MIT). One Durable Object
  workspace per (organization, thread); codemode backend only (stable
  upstream); container backend refused behind
  `COMPUTER_CONTAINER_ENABLED=false` (experimental upstream). REST under
  `/v1/workspace` (ensure, list, read, write, exec, usage, destroy) and
  MCP at `/mcp` (initialize, tools/list, tools/call) over the same
  operations. Auth is a five-minute HMAC token T3OS mints per call naming
  organization, agent, thread and level; the workspace is derived from
  the claims, never named by the caller. Exec egress goes through a
  gateway entrypoint whose allowlist is host-set per run — module code
  cannot widen it, HTTPS only, redirects manual.
- `computer_workspace` capability — binding levels off/read/write
  (default off), tools `workspace_list_files`, `workspace_read_file`,
  `workspace_write_file`, `workspace_exec`, `workspace_usage`.
  `workspace_exec` is `always_requires_approval`: a binding cannot waive
  the person's approval. Voice hands off to the text twin.
- `app/services/computer_workspace.py` — the only path to the sidecar:
  deployment switch + organization allowlist + sidecar config gate,
  credential scan (`holds_credential`) on writes and exec source/input,
  per-exec egress held inside the operator ceiling, and an audit entry
  (`computer_workspace.exec`) for every exec — run, failed or refused —
  with command hash/summary, backend, egress allowlist, exit code,
  duration and `cost_estimate_usd` (null until measured, below).

Deferred explicitly: publishing a workspace file straight into Shared
Memory (needs its own provenance + secret-scan design on the publish
path); worker-shell and container backends; the `codemode:browser`
module; any client organization (data-residency check first — workspace
files and exec run on Cloudflare's network).

## Enable steps (operator, in order)

Nothing here is done by merging the PR. Steps 1–2 spend money; they need
their own approval.

1. **Plan check.** Dynamic Workers (the Worker Loader binding codemode
   mints isolates through) require the **Workers Paid** plan
   (US$5/month account minimum, includes 1,000 unique Dynamic Workers,
   10M requests, 30M CPU ms; verify current pricing at
   developers.cloudflare.com/dynamic-workers/pricing). Check the account
   plan in the dashboard; upgrade only on approval.
2. **API token.** The existing Pages token (Pages Edit + Account Settings
   Read + User Details Read) **cannot** deploy Workers. Create a custom
   token at dash.cloudflare.com/profile/api-tokens with exactly:
   - Account → Workers Scripts → Edit (uploads the Worker, the Durable
     Object migration and the secret)
   - Account → Account Settings → Read (wrangler resolves the account)
   - User → User Details → Read (wrangler identity check)

   Store it in Key Vault as `cloudflare-workers-deploy-token` (name only
   here; never in the repo or chat). Revoke it after the deploy if no
   redeploy is planned; recreate for the next one.
3. **Shared secret.** Generate a random secret (32+ bytes), store it in
   Key Vault as `computer-workspace-shared-secret`, and set the same
   value on both sides:
   - Worker: `wrangler secret put COMPUTER_WORKSPACE_SHARED_SECRET`
   - T3OS staging env: `COMPUTER_WORKSPACE_SHARED_SECRET` (from Key
     Vault, like other deployment secrets)
4. **Deploy the sidecar** (from a checkout of the merged commit):

   ```sh
   cd workers/computer-workspace
   bun install
   bun run test && bun run typecheck
   CLOUDFLARE_API_TOKEN=<from Key Vault> bunx wrangler deploy
   curl https://t3os-computer-workspace.<account>.workers.dev/healthz
   # {"ok":true,"backend":"codemode","container_enabled":false}
   ```

5. **Turn it on for staging, T3 organization only:**

   ```sh
   COMPUTER_WORKSPACE_ENABLED=true
   COMPUTER_WORKSPACE_ORGANIZATION_IDS=["<T3 organization UUID>"]
   COMPUTER_WORKSPACE_SIDECAR_URL=https://t3os-computer-workspace.<account>.workers.dev
   COMPUTER_WORKSPACE_SHARED_SECRET=<from Key Vault>
   COMPUTER_WORKSPACE_EGRESS_ALLOWED_HOSTS=[]   # empty = no egress
   COMPUTER_WORKSPACE_CONTAINER_ENABLED=false
   ```

   Restart staging, bind one pilot agent at `write`, publish, and run
   the test tasks below. Production stays off until the pilot passes and
   a separate order enables it there.

## Pilot test tasks (success criteria)

1. **CSV transform.** Write `/workspace/in.csv`, approve an exec that
   reads it with `node:fs/promises`, transforms it and writes
   `/workspace/out.csv`; read the result back. Pass: correct output, one
   approval seen, one `computer_workspace.exec` audit entry with exit 0.
2. **Persistence.** In a later run of the same conversation, list and
   read `/workspace/out.csv` without rewriting it. Pass: file present
   (Durable Object storage survives runs).
3. **Egress denied.** Approve an exec that fetches
   `https://example.com/` with no egress hosts named, then again naming
   a host outside the operator ceiling. Pass: first fetch returns 403
   from the gateway; second is refused by T3OS before the sidecar, and
   both attempts are in the audit trail. Then set
   `COMPUTER_WORKSPACE_EGRESS_ALLOWED_HOSTS=["example.com"]`, restart,
   and the named-host fetch succeeds.
4. **Credential refusal.** Ask the agent to write a file containing a
   fake API key. Pass: refused by the secret scan, nothing written.
5. **Organization gate.** Bind the capability on an agent in another
   organization. Pass: every tool refuses; no workspace is created.
6. **Cost per task.** After the tasks above, read the account's Workers
   usage (dashboard → Workers → the sidecar → Metrics, and Billing →
   usage for Dynamic Workers) and divide the pilot-period Dynamic
   Workers + Durable Objects cost by `workspace_usage`'s exec count.
   Record the number here and only then consider filling
   `cost_estimate_usd`. Until then it stays null — an honest gap, not a
   guess.

## Exit / delete

1. Set `COMPUTER_WORKSPACE_ENABLED=false` on staging (and anywhere it
   was enabled); restart. The capability refuses everything from that
   point; Shared Memory records remain untouched.
2. Destroy pilot workspaces: `DELETE /v1/workspace` with a write token
   per thread, or delete the whole Worker and its Durable Objects:
   `bunx wrangler delete --name t3os-computer-workspace` (removes the
   Worker; Durable Object storage goes with the namespace — confirm in
   the dashboard that no `ComputerWorkspace` namespace remains).
3. Revoke the deploy token, delete the Worker secret with the Worker,
   and remove `computer-workspace-shared-secret` from Key Vault.
4. Leave the code merged and off, or remove the capability in a follow-up
   PR if the pilot verdict is reject.

## Weak spots known at merge

- The sidecar has never run against a real Cloudflare account: typecheck
  passes against the pinned package and the policy layer is unit-tested,
  but Durable Object + Dynamic Worker behaviour (egress gateway props,
  exec result shape, persistence) is proven only by the test tasks
  above.
- `wrangler dev` locally is the cheapest first smoke before any spend:
  it exercises the DO and codemode isolate on the operator's machine.
- Cost per task is unmeasured; the audit field is null on purpose.
- One workspace per thread means a long-lived thread accumulates files;
  there is no TTL or quota in the pilot beyond Cloudflare's ~10 GB
  per-workspace limit. Destroy is manual.
