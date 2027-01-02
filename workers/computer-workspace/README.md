# Computer Workspace sidecar

One Cloudflare Computer workspace per (organization, thread) for the T3OS
pilot, codemode backend only. T3OS is the only caller: it mints a
five-minute HMAC token naming the organization, agent, thread and binding
level, and the workspace is derived from those claims.

- `src/index.ts` - the Worker, the Durable Object, the egress gateway,
  REST under `/v1/workspace`, MCP at `/mcp`.
- `src/policy.ts` - token verification, path rules, the egress allowlist.
  Pure, and unit-tested without a Worker runtime.
- `@cloudflare/computer` is pinned (0.11.6, MIT). The container backend
  is experimental upstream and refused here; `COMPUTER_CONTAINER_ENABLED`
  stays `false` in the pilot.

```sh
bun install
bun run test        # policy tests
bun run typecheck   # tsc against the pinned package
bun run dev         # local Worker + Durable Object (needs no account)
```

Deploying needs a Workers Paid plan (Dynamic Workers) and a token with
Workers Scripts + Durable Objects scopes - the existing Pages token
cannot do it. Exact steps, secrets and pilot test tasks:
`docs/design/computer-workspace-pilot.md`.
