# Computer Workspace

A persistent working directory per conversation thread, on
[Cloudflare Computer](https://github.com/cloudflare/computer) (MIT),
behind the sidecar Worker in `workers/computer-workspace/`. Files survive
between runs; small ECMAScript modules run against them in the stable
codemode backend (a fresh Dynamic Worker per exec).

This is a **pilot**, scoped on purpose:

- Off by default, and closed three ways: the deployment switch, an
  organization allowlist the operator names (the pilot holds the T3
  organization only), and the sidecar address plus shared secret.
- No credentials, logins or purchasing. Writes and exec source are
  scanned with the platform credential detector and refused on a hit.
- Exec always needs a person's approval (`always_requires_approval` on
  `workspace_exec`); a binding cannot waive it. Every exec - run, failed
  or refused - is audited with its command hash, egress allowlist, exit
  code and duration.
- Egress is default-deny. An exec may name only hosts inside the
  operator's ceiling; the Worker enforces the per-exec allowlist at its
  gateway, so module code cannot widen it.
- The container backend is experimental upstream and stays off; codemode
  only. The browser module is out of the pilot.
- Shared Memory stays the source of truth. The workspace is a disposable
  working set: results are read back and recorded like any other
  evidence. Publishing a workspace file straight into Shared Memory is
  deliberately deferred - it needs its own provenance and secret-scan
  design on the publish path.

What it deliberately does not do: replace `sandbox`/`coding_agent` on
this deployment's own infra, drive a desktop or sign into apps, or hold
client-organization data. Workspace files and exec run on Cloudflare's
network, which is why the organization gate exists.

Enable steps, pilot test tasks and exit steps:
`docs/design/computer-workspace-pilot.md`.
