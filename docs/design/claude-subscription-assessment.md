# Claude subscription compliance assessment

Assessment for [#328](https://github.com/t3grp/agenticos/issues/328), written
2026-12-12 against `t3` at `1533ffc37`. This is a decision record, not an
implementation. **Nothing in this document activates a runtime, touches a
credential, spends subscription allowance, or deploys anything.** It
consolidates the assessment already recorded on #328 (2026-12-03) and checks
it against the current tree and Anthropic's current published pages.

Question: members want to use their own Claude Pro/Max subscription inside
AgenticOS. Which routes, if any, are established as compliant?

## Verdict matrix

| Route | Verdict | Basis |
| --- | --- | --- |
| Generic gateway: `subscription_accounts` / CLIProxyAPI routing Claude.ai credentials | **Not established compliant; treat as prohibited until Anthropic approves in writing** | Anthropic's legal page bars third-party developers from offering Claude.ai login in their own applications or routing requests through Free/Pro/Max/Ultra plan credentials on behalf of users, and from collecting, storing, or intermediating Claude.ai credentials or session tokens. A gateway that holds each person's sign-in and proxies model traffic is exactly that shape. |
| SDK-backed ACP: `claude-agent-acp` 0.99.1 → Agent SDK `query()`, with CLI `--claudeai` login exposed through ACP terminal auth | **BLOCK subscription login until Anthropic gives prior written approval** | The Agent SDK overview requires prior approval for third-party products offering claude.ai login or consumer rate limits, including agents built on the SDK, and directs developers to API-key auth instead. The unmodified-binary allowance does not clearly settle an SDK-driven wrapper. |
| Direct unmodified interactive CLI: published `claude` binary in a per-user PTY, first-party login, no token handling by AgenticOS | **Conditional GO** — the only subscription route with a published allowance, subject to the gates below | The legal page permits an end user to sign in to the unmodified Claude Code binary with their own subscription, including where a platform hosts it, provided the operator has agreed to the Commercial Terms, the binary and all built-in auth methods stay intact, each user authenticates and is billed directly, and there is no resale or intermediation. |
| User-owned API key (Console / cloud provider credential) | **GO** | This is the auth method Anthropic directs third-party products to. Already supported through vault-key model profiles; no subscription question arises. |

Excluded from every subscription route: `claude -p` (documented by Anthropic
as an SDK query, so it falls under the SDK rule, not the interactive-CLI
allowance) and `claude setup-token` (prints a long-lived token for scripts;
collecting or storing it is credential intermediation).

## Evidence

Vendor pages, re-read 2026-12-12 (legal page updated 2026-10-30, SDK
overview updated 2026-12-02):

- [Claude Code legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)
  — Commercial Terms requirement for running Claude Code in a product;
  unmodified binary; no auth method removed or restricted; no paying for,
  reselling, or intermediating usage; each end user authenticates with their
  own API key, subscription credentials, or cloud credential and is billed
  directly. The authentication section separately bars offering Claude.ai
  login in third-party applications, routing through plan credentials on
  behalf of users, and collecting/storing/intermediating Claude.ai
  credentials or session tokens, while preserving sign-in to the unmodified
  binary. Enforcement may happen without prior notice.
- [Claude Agent SDK overview](https://code.claude.com/docs/en/agent-sdk/overview)
  — prior approval required to offer claude.ai login or rate limits in
  third-party products, including SDK-built agents; API-key auth otherwise.
  Branding: "Claude Agent" is the permitted name; "Claude Code" is not
  permitted as a product or feature name.
- [Authentication](https://code.claude.com/docs/en/authentication) — login is
  the CLI's own browser OAuth with a code-paste fallback; there is no
  documented device-code flow for an embedding app to implement.
  `CLAUDE_CONFIG_DIR` relocates the credential file and keys the macOS
  Keychain entry, so a distinct config directory reads a distinct credential
  entry.
- [CLI reference](https://code.claude.com/docs/en/cli-reference) — `claude -p`
  is the SDK query path.

Current tree, verified 2026-12-12:

- Generic gateway ships and is opt-in: `subscription-gateway` compose service
  behind the `subscriptions` profile (`docker-compose-prod.yml`,
  `docker-compose-dev.yml`), state in the `subscription_accounts` volume.
  `backend/app/subscription_gateway/_instances.py` runs one CLIProxyAPI
  process per person-per-organization scope, loopback only, own sign-in
  directory (mode 0700) and random keys; `_server.py` admits `claude` among
  its sign-in providers. `docs/models.md` (Subscription accounts) documents
  Claude (Pro, Max) connect, per-person routing, refusal for runs with no
  person behind them, and a console risk statement that vendors may limit or
  suspend accounts. That risk statement allocates account risk; it is not
  evidence of Anthropic's permission.
- Desktop ACP path still pins `@agentclientprotocol/claude-agent-acp`
  0.99.1 (`desktop/runtime/package.json`), launched via
  `desktop/src-tauri/src/coding_runtime.rs`.
  `docs/design/native-conversation-runtimes.md` confines the native Claude
  conversation to the initiating member's private Desktop chat and states
  the CLI owns auth and refresh. Note the tension this assessment flags:
  `CLAUDE_NATIVE_CONVERSATION_ENABLED` defaults to `True`
  (`backend/app/core/config.py`), while the SDK rule above blocks
  subscription login through that adapter absent prior approval. The
  deployed value was not verified for this assessment.
- Legacy `claude-subscription` profiles remain in code
  (`backend/app/core/claude_subscription.py`: provider id, sonnet/opus/haiku
  aliases, non-secret owner identity only — no OAuth credential type).
  `backend/app/services/model_profile.py` treats them as personal sign-ins:
  a profile without a personal owner is inaccessible, and the platform never
  picks a sign-in profile for somebody else.
- PR #329 (desktop private Claude Code subscription CLI, the PTY route) was
  closed unmerged on 2026-12-12. Its design notes on #328 remain the
  reference for the conditional-GO route: Windows-first ConPTY with
  kill-on-close Job Object, identity verified against the server's
  `/api/v1/auth/me` rather than a page-supplied UUID, feature-gated off by
  default. Compilation and logout/account-switch behaviour were never
  verified.

## Isolation, lifecycle, storage, backups

Direct-CLI route (conditional GO), required shape:

- One published, unmodified `claude` process per initiating user, in that
  user's private Desktop session only. No web, mobile, shared/team, hosted
  API, voice, or scheduled execution may borrow it.
- Authentication happens entirely inside the CLI's own flow. AgenticOS never
  intercepts, extracts, stores, proxies, logs, or telemeters tokens, login
  codes, or PTY auth output. No org-key fallback on failure.
- Per-user isolation via an app-private `CLAUDE_CONFIG_DIR` per AgenticOS
  user, bound to a server-verified identity (not a page-supplied UUID).
  Account switch or logout stops the session, clears continuations and
  consent, and requires CLI sign-out/re-auth. If same-OS-user isolation
  cannot be guaranteed without reading credentials, the route stays disabled
  for that case.
- Refresh and credential lifecycle belong to the CLI. AgenticOS must not
  copy credential files into its database, vault, backups, or support
  bundles. The config directory is user-local state: exclude it from
  AgenticOS backup/restore, and treat its loss as "sign in again", never as
  data to recover. Deleting the local profile directory on unlink/account
  removal is the only credential-adjacent operation allowed, and it must not
  read the contents.
- All built-in auth methods stay available (subscription, API key, cloud);
  disabling one to force a route would break the unmodified-binary
  condition.

Generic gateway route (current shipped shape), for contrast: sign-in state
lives server-side in the `subscription_accounts` volume, one directory per
scope, deleted by background job when a member leaves or an organization is
deleted. That is storage and intermediation of Claude.ai credentials by the
platform — the pattern the legal page bars — regardless of how well the
per-scope isolation works. Backups of that volume would copy live
credentials; any deployment running it should treat the volume as
credential-bearing in backup, restore, and incident handling until the route
is decided.

## Limits of the conditional-GO route

- Interactive only: no `claude -p`, no Agent SDK `query()`, no ACP adapter
  for subscription auth. Automation, background runs, and API-triggered runs
  cannot use a member's subscription; they need an API key.
- Tools and attachments are whatever the interactive CLI itself offers in
  that terminal. Platform tools, structured answers, and multimodal prompt
  plumbing from the Pydantic AI runtime do not carry over; the native-runtime
  design already refuses those surfaces explicitly.
- Usage is bounded by the member's own plan limits and Anthropic's
  ordinary-individual-usage assumption. AgenticOS cannot measure or budget
  it per token; runs are unpriced.
- Branding: the feature may say it runs Claude Code in plain text; it may
  not be named "Claude Code" or imply Anthropic endorsement.
- Desktop-only and per-person: it does not give the organization a shared
  model, and it does not help members without a Desktop install.

## Migration impact: legacy `claude-subscription` profiles

- Existing profiles keep their API id and personal-owner binding; nothing in
  this assessment changes stored data. They resolve only for their owner and
  are never auto-picked for others, so disabling a route does not strand
  shared agents — it strands only the owner's own chats on that profile.
- If the Lead disables the generic Claude route (see decisions), owners need
  a visible path: profile stays listed but refuses with a reason, or is
  converted by the owner to an API-key profile. Silent fallback to an org
  key would spend somebody else's money and must not happen.
- If the direct-CLI route is revived, it is a runtime selection, not a model
  profile; legacy profiles do not migrate into it automatically. Members
  would sign in again inside the CLI.
- Gateway sign-in state for Claude should be deleted, not exported, if the
  generic route is turned off: disconnect accounts, let the existing
  deletion jobs run, and confirm the per-scope directories are gone before
  treating the volume as non-credential-bearing.

## Open Lead decisions

1. **Send the vendor question?** Drafted on #328, not sent. Two variants:
   whether the SDK-backed ACP wrapper needs prior written approval, and
   whether presenting the CLI's own interactive terminal inside Desktop
   stays within the unmodified-binary allowance. Sending it is the only way
   to convert BLOCK/conditional into established compliance.
2. **Commercial Terms coverage.** Attested by the user on 2026-12-03, not
   independently verified; no agreement reference is on record. The
   conditional GO depends on the operating entity actually being covered
   for this product.
3. **Generic Claude route in production** (see #390): keep enabled under the
   console risk statement, restrict it, or disable Claude sign-in in the
   gateway while keeping other providers. This assessment finds no
   published permission for it.
4. **Native Claude conversation default:** `CLAUDE_NATIVE_CONVERSATION_ENABLED`
   defaults to `True` while its adapter is the BLOCK route for subscription
   login. Decide whether the default flips off, or the picker restricts that
   runtime to API-key/cloud auth, until decision 1 resolves.
5. **Revive #329 or not:** the PTY implementation was closed unmerged with
   unverified compilation and account-switch behaviour. Reviving it only
   makes sense after decisions 1–2, and it needs the identity, isolation,
   and teardown proof its design notes list.

## No-activation statement

This document changes no code, configuration, default, or deployment. No
runtime was activated, no credential was read or moved, no vendor message
was sent, and no subscription allowance was spent in producing it. Enabling
any route above is a separate Lead decision with its own implementation and
acceptance evidence.
