# App marketplace: publish, browse and install app packages

Status: **design proposal for issue #416, 2026-12-12**. No runtime code in
this change. Slice 1 (package export) is scoped at the end; it is not built
here because three decisions below change shared portability contracts and
need a Lead call first.

## Goal

A client discovers an app built in another workspace, installs it into their
own organization, and owns the copy: app page, tables, workflows, agents and
skills, rewired to their own data and connections. Installing never shares
records, secrets or connections with the publisher.

"Workspace" in this document means an organization, the tenant boundary that
already exists. There is no separate workspace entity for these resources.

## What exists today

Verified on `t3` at `d2683cec3`. No marketplace or package model exists.
About 70% of the machinery does, in two adjacent systems this design extends
instead of replacing:

- **Portability bundles** (`backend/app/services/portability/`,
  `backend/app/schemas/resource_bundle.py`): versioned data-only manifest
  (`agenticos.bundle` v1), selectable content layers, schema-declared
  reference discovery (`x-resource` metadata), ID rebinding on import,
  bounded ZIP transport with content-addressed assets, preview with
  per-resource create/reuse/skip. Roots are **agent or workflow only**.
  `BundleResourceKind.APP`/`TABLE` and layers `table_rows`/`app_assets` are
  declared but have no definition model, source reader or create path.
- **Solutions** (`backend/app/services/solution.py`): install-only manifest
  to private drafts, manifest SHA-256 plan, idempotency receipt
  (`SolutionInstallation`). No export direction, no app, no table.
- **Catalogs** (agent templates, skill gallery): on-disk folders with a
  markdown manifest, cached catalog service, list + install endpoints,
  two-level browse dialog, install copies into the org as an ordinary row.
  Agent template install creates a **draft**; a person publishes. Installed
  detection is by name and provenance is dropped after install — a gap this
  design closes, not a pattern to copy.
- **Consent disclosure** for apps: bindings resolve to tables, fields,
  filters and derivations, rendered in words with a fingerprint the owner
  confirms before data serves (`artifact_bindings.py`,
  `consent-disclosure.tsx`). This is the seed of the install consent screen.
- **Opt-in updates**: shipped-agent update dialog shows per-field diffs and
  applies with a revision token; nothing auto-applies. Skill library compares
  fingerprints and updates only unedited copies.
- **Workflow portability**: `workflows/graph/portable.py` strips every
  deployment pin and pinned output, listing them as unresolved requirements.
- **Audit**: hash-chained per-org `AppAdminAuditLog` with a service writer.

Critical gaps: app and table have no portable definition; bundle keys are
`kind/<source-uuid>` with `source_id` carried (tenant-identifying, must be
rekeyed); no provenance/version tracking on installed copies; sharing stops
at the org boundary, so a cross-org listing store is entirely new.

## Package format

A package is a ZIP with one manifest and content-addressed assets, reusing
the portability archive rules (bounded size/file count, no symlinks, SHA-256
per asset, strict path validation — the skill-package import precedent).

```text
package.zip
  manifest.yaml          # identity, version, contents, requirements
  resources/<key>.yaml   # one definition per resource, logical keys only
  assets/<sha256>        # app bodies, skill files, media, seed files
  LICENSE                # publisher-chosen licence text, if any
```

The manifest is the contract. Resource definitions reuse the portability
content models where they exist (agent, workflow, skill, context, model and
MCP requirements) and add the three missing ones (`AppContent`,
`TableContent`, `TableViewContent`).

```yaml
format: t3os.app-package
format_version: 1
package:
  id: com.example.invoice-desk        # reverse-DNS, publisher-owned, immutable
  name: Invoice Desk
  version: 1.2.0                     # semver, immutable once published
  publisher:
    org: <publisher org id>          # set by the server at publish, not authored
    display_name: Example Studio
  license: MIT                       # SPDX id or "proprietary"; LICENSE file optional
  attribution: Example Studio        # shown on listing and installed copy
  summary: Chase invoices from one page.
  category: finance                  # i18n key, same set as catalog industries
contents:
  app: app/main                      # logical key of the entry app, optional
  resources:
    - {key: app/main, kind: app}
    - {key: table/invoices, kind: table, views: [view/open, view/overdue]}
    - {key: workflow/chase, kind: workflow}
    - {key: agent/clerk, kind: agent}
    - {key: skill/invoice-rules, kind: skill}
requirements:
  connections:                       # declarations only, never credentials
    - {key: gmail, catalog_key: composio-gmail, tools: [search, read], scope: personal}
    - {key: crm, catalog_key: <mcp catalog key>, scope: organization}
  secrets:
    - {key: billing_api_key, kind: api_key, label: Billing API key}
  models:
    - {key: clerk_model, provider: anthropic, model: <model id>}
  permissions: [artifacts:edit, tables:create, tables:edit,
                workflows:create, agents:edit, skills:edit]
seed:
  table/invoices: {rows: assets/<sha256>, mode: sample}   # optional, off by default
integrity:
  manifest_sha256: <hash of canonical manifest without this block>
  assets: {<sha256>: <bytes>, ...}
```

Rules:

- **Logical keys only.** No source UUIDs anywhere, including resource keys,
  column ids inside table definitions (columns get logical keys; link,
  lookup, rollup and formula references use them), binding field maps, view
  configs, row policies and workflow pins. The publisher's org id in
  `publisher.org` is the one deliberate exception: it is the listing's
  identity, set server-side.
- **Version is immutable.** Publishing the same `package.id` + `version`
  twice is refused. A fix is a new version. This is what makes diffs,
  fingerprints and revoke meaningful.
- **App entry is optional.** A package can be tables + workflows with no
  page, or a page with no tables. The entry app is what the listing opens.
- **App body format is carried, not assumed.** `AppContent.media_type`
  records what the body is (`text/html`, `text/markdown`, and the React
  artifact format from #411 once it lands). Packages do not block on #411;
  install refuses a media type the deployment cannot serve, by name.
- **Requirements are declarations.** Connections name a catalog key, tool
  ceiling and scope (personal or organization). Secrets name a kind and
  label. Models name provider and model. Nothing carries a token, URL with
  credentials, account email, or connection id. This matches the existing
  `PersonalMcpServerRef` shape, which is already a pure declaration.
- **Seed data is opt-in per table, sample-labelled, and capped.** Structured
  rows keyed by column logical key, not CSV (CSV loses types, links and
  media). Seed rows never carry record grants, history, creator, source, or
  `external_id`. User/agent/link/media cells are dropped or remapped to seed
  rows in the same package; anything else is refused at export, listed in
  the preview.

## Export (publish side)

Export starts from one app (or, later, a workflow or table) and walks its
dependency closure: app bindings and actions → tables → linked tables,
views, workflows → agents, skills, connections, secrets, models. The
binding closure (`bindings.reach`) already computes most of this.

Three gates, in order:

1. **Authority gate.** Every included definition must be one the exporter
   owns or can edit. View access is not enough: builder role views almost
   everything (`*:view = ALL`, `edit = SHARED`), and today's bundle export
   only checks read access per source. Resources the exporter can only view
   become named requirements or block the export, listed by name. This is
   the single most important difference from org-to-org transfer.
2. **Scrub gate.** Schema-level stripping removes identity and authority
   fields: owner/creator/publisher user ids, member/group ids in
   notifications, approvals, row policies and record grants, public keys and
   password hashes, embed origins, consent and follower rows, webhook source
   ids, event-source and channel-bot ids, table-trigger execution principal,
   workflow `error_workflow_run_as`, connection tokens and account identity,
   secret ids (→ named requirements), model `base_url`/`params` (→ provider
   requirement). Pinned workflow outputs and file bindings are stripped, as
   portable export already does.
3. **Disclosure gate.** Free text cannot be scrubbed by schema: app body,
   agent instructions, skill files, descriptions, canvas and node notes,
   code-node source, HTTP node headers and URLs, prompt and data node
   configs, column defaults, document templates, formula literals, and
   filter values in bindings and views can all embed client names, records
   or keys. Export therefore shows a preview — every resource, every
   free-text field by location, every literal filter value, every external
   URL — and requires explicit publisher attestation that the package
   contains no client data. Automated secret-pattern scanning over free
   text is new code and is part of slice 1, as a warning layer under the
   attestation, not a substitute for it.

Version choice is explicit and uniform: export takes the **published**
workflow version, the **published** agent version, and the **served**
(consented) app version — what users actually run, not drafts. Today's
bundle export uses drafts; marketplace export must not silently publish
unreviewed draft work. A resource with no published/served version blocks
export, named in the preview.

Publishing writes a listing: package id, version, publisher org, manifest,
asset bundle in file storage, integrity hash, state
(`draft → listed → unlisted → revoked`), timestamps. Re-publishing from the
same source resources creates a new version of the same package id; the
export preview shows the diff against the last published version.

## Install

Install is a clone into the installer's org. Nothing is shared, linked or
synced afterwards.

**Consent screen first.** One screen, grouped by consequence, no helper
text. It lists exactly:

- Created: app page, each table with column count, each view, each workflow
  with its trigger kind, each agent with budget and capabilities, each skill.
- Needs from you: each connection to connect (personal ones per member),
  each secret to supply, each model to confirm.
- Access granted: table operations the app and agents will hold, workflow
  actions that send or write externally, approval policy per action.
- Seed rows, if any, with count and a toggle, default off.
- Publisher, version, licence, and what uninstall removes.

Install requires the composite permission set from the manifest
(`permissions` above), checked server-side; the button is hidden without
it, following the `canProvisionTables` precedent.

**Clone mechanics.** One transaction per install (the Solutions precedent),
idempotency receipt keyed by installer org + package id + version:

1. Create tables in dependency order (link targets first), new UUIDs,
   schema version 1 from `TableContent`, views rewired to new column ids.
2. Create skills, then agents as **drafts** with table bindings, skill
   bindings and model/connection requirements rewired to the clones.
   A person reviews and publishes, as with agent templates.
3. Create workflows as **drafts, triggers disabled**. Schedule, webhook,
   table-record and channel triggers stay off until the installer enables
   each one; enabling is where webhook secrets and event sources are minted
   in the installer's org. Human-approval nodes keep their approver as a
   requirement to assign, never a copied member id.
4. Create the app last, bindings and actions rewired to cloned tables,
   workflows and agents, visibility private, owner = installer, no public
   link, data consent in the normal not-yet-consented state.
5. Seed rows last, only if toggled on, marked as sample data.
6. Write the install record: package id, version, manifest hash, map of
   logical key → created resource id, installer, timestamp. This record is
   what updates, uninstall and audit hang off. Provenance is also stamped
   on each created resource (source package + version + fingerprint), so a
   copy is identifiable even if the install record is lost.

Name collisions are per-org (table name, workflow/agent slug, skill name,
app agent+name): install suffixes the display name (`Invoice Desk (2)`)
and reports every rename in the receipt. It never reuses an existing
resource silently; reuse is a per-resource choice in the consent screen
only where the kind supports it (skills, model profiles).

**Ownership.** The installer owns every clone outright. Publisher edits,
unpublish and revoke never touch installed copies. Installer edits never
reach the publisher or other installers. There is no sync in either
direction; the only channel back is a new package version.

**Uninstall** removes exactly the resources in the install record that are
still recognisably the clones (fingerprint or provenance match), in reverse
dependency order, and lists anything it kept because the installer changed
or re-bound it. Data the installer created in cloned tables is theirs:
uninstall warns with row counts and requires explicit confirmation per
table with rows.

## Versioning and updates

- The catalog shows installed version and latest version. An update is
  **notify → diff → opt-in apply**, never automatic (shipped-agent update
  precedent).
- Diff is per resource, definition-level: app body diff, table schema diff
  (columns added/renamed/retyped/removed), workflow graph diff, agent spec
  diff, requirement changes (new connection, wider tool ceiling, new
  secret). Requirement widening is called out separately and re-consented.
- Apply is three-way where it matters: package v1 (as installed), package
  v2, installer's current copy. Resources the installer never edited
  (fingerprint match) update cleanly. Edited resources show the conflict
  and default to keeping the installer's version; the installer picks per
  resource.
- **Table schema migration on upgrade** goes through the existing schema
  version machinery: additive columns apply directly; renames map by column
  logical key; type changes and removals require explicit confirmation and
  never delete installer rows. Seed data is never re-applied on upgrade.
- **Installer data is never overwritten.** No update path writes records,
  record bodies, media, or grants.
- Skipping versions is allowed; the diff is always installed → target.

**Unpublish** removes the listing from browse; existing installs keep
working and can still uninstall; no new installs, no updates.
**Revoke** is the safety path (malicious or rights-violating package):
listing removed, installs flagged in-org with the reason, updates blocked,
and — only for a confirmed security revoke — installed workflows' triggers
disabled and app data consent withdrawn, with audit entries. Revoke never
deletes installer data or resources. Who can revoke (publisher, platform
admin, both) is a Lead decision below.

## Publisher model

Recommendation: **T3-curated first, open publishing as a later phase.**

- Phase 1: only T3's own orgs publish. Listings are reviewed by the team
  that built them. This matches "clients across the board select apps and
  install into own workspace" — the value is T3's applications reaching
  every client, not a two-sided market on day one.
- Phase 2 (separate decision): any org publishes, with review/moderation
  queue, publisher identity verification, report/takedown path, and the
  revoke semantics above exercised for real. The package format and install
  path do not change; only listing admission does.
- Pricing/billing: none in phase 1. The manifest reserves no price field;
  if billing comes, it attaches to the listing (per-install or subscription
  entitlement checked at install and update), not to the package bytes, so
  already-installed copies are never retroactively gated.

Both are Lead decisions; the design does not block on them because curated
listings use the same store with an admission flag.

## Security

A package is untrusted code and data, including T3's own once it crosses an
org boundary.

- **App body** runs under the existing artifact sandbox and data-consent
  model; install grants no data access by itself. Bindings reach only the
  cloned tables named in the manifest; the consent fingerprint covers the
  rewired bindings. The #411 React format inherits the same rule: sandbox
  first, bindings declared, no ambient org access.
- **Workflows** install as drafts with triggers disabled. Code nodes run in
  the existing sandbox. External-send and write actions keep approval
  policies from the definition; install cannot lower an approval below the
  platform floor for that action kind. HTTP nodes get no copied headers or
  credentials; URLs are disclosed in consent.
- **Table formulas** are computed at read by the existing engine; formula
  literals are disclosed at export and install. Row policies install
  rewired to cloned columns, with member/group references converted to
  requirements the installer assigns — a package cannot grant access to
  anyone.
- **Agents** install as drafts with declared capabilities and budget shown
  in consent; capabilities that reach outside the org (MCP, channels,
  coding) bind only to connections the installer supplies.
- **Connections and secrets are never copied.** Composio and subscription
  accounts are personal: each member connects their own, exactly as today.
  Organization connections are created by the installer's admins. A package
  that needs a connection the installer has not supplied installs with that
  requirement visibly unmet, not silently degraded.
- **Install-time grants** are least-privilege and enumerated in consent:
  app/agent table operations, workflow action ceilings, skill bindings.
  Nothing in a package can grant org roles, share resources externally, or
  create public links.
- **Integrity**: manifest hash + per-asset SHA-256 verified at publish,
  browse and install; a mismatch refuses install. Package signing
  (publisher key, verified at install) is phase 2 with open publishing;
  curated phase 1 relies on server-side publisher identity plus hashes.
- **Audit**: publish, unpublish, revoke, install, update, uninstall each
  write hash-chained audit entries in the acting org (and the publisher org
  for listing events), with package id, version and manifest hash in
  `details` — never package content.
- **Export is the leak surface**, covered by the three gates above. The
  acceptance test is adversarial: export an app whose tables, filters,
  instructions and body contain marked client strings, then prove none of
  them appear in the package bytes.

## UX

Per clear-ux-dx-ax: structure and names carry meaning; no helper text, no
taglines, no secondary labels explaining the obvious.

- **Nav**: "Marketplace" beside "All pages" in the Apps group
  (`nav-sections.ts`, `ROUTES`, `nav.*` keys, and the backend
  `NavigationEntry` mirror). Gated on install permission.
- **Browse** (`/marketplace`): search + category filter (`ListFilters`),
  card grid reusing `TemplateLibraryItem` shape — thumbnail, name,
  publisher, version, category. Installed state on the card. No ratings,
  no download counts in phase 1.
- **Detail** (`/marketplace/[id]`): name, publisher, version, licence;
  contents list (app, tables, workflows, agents, skills) as named rows;
  requirements list (connections, secrets, models); version history;
  Install button. Screenshots come from the app thumbnail machinery.
- **Install**: the consent screen above, then receipt listing created
  resources with links and any renames. Unmet requirements stay listed on
  the installed app until supplied.
- **Publish**: from the app's overflow menu, "Publish to marketplace" →
  export preview (closure, disclosure, attestation) → listing form (name,
  summary, category, licence) → publish. Re-publish shows version diff.
- **Updates**: badge on the installed card; detail page shows diff and
  Apply. No banners, no nagging.
- One new i18n namespace (`marketplace`) plus `nav.marketplace`, English
  only, following the fork's locale rule.

## Slices

Sizes are relative (S/M/L) for one builder with review.

1. **Package export (M).** `AppContent`/`TableContent`/`TableViewContent`
   definition models; logical-key rekeying for marketplace export (bundle
   transfer keeps source ids — separate export mode, shared content
   models); dependency closure walk from an app; authority gate
   (edit/owner per definition); scrub gate; disclosure preview API;
   secret-pattern scan; manifest + ZIP writer; publish listing store
   (package, version, state, bundle in file storage); audit actions.
   Proof: export a working app with tables/workflows/agent in a test org;
   adversarial scrub test (marked strings absent from bytes); preview lists
   every free-text field and literal; re-export diffs against last version.
2. **Catalog and browse (M).** Listing read APIs (browse, detail, versions)
   honouring console catalog policy; `/marketplace` + detail route; nav
   entry in all three places; publish UI from app menu using slice 1
   preview. Proof: screenshots desktop/phone, light/dark; curated listing
   visible to a second org, draft/unlisted not visible.
3. **Install flow (L).** Consent screen; clone transaction with ID
   remapping and binding rewiring; drafts + disabled triggers; install
   record + provenance stamps; receipt; uninstall; audit. Proof: install
   into a clean test org, app serves cloned tables after consent, workflow
   runs manually, triggers off until enabled, second member connects own
   Composio account, uninstall removes clones and keeps installer rows
   only with confirmation; screenshots of consent and receipt.
4. **Versioning and updates (M).** Update detection, definition diffs,
   three-way apply per resource, table schema migration on upgrade,
   requirement re-consent, unpublish/revoke. Proof: publish v2 with schema
   change, installer with edited workflow and real rows upgrades, rows and
   edits intact, edited resource conflict shown not overwritten.

Dependencies: slice 2 needs slice 1's listing store; slice 3 needs slice
1's format frozen; slice 4 needs slice 3's install record. #411 is not a
dependency; packages carry its media type when it lands.

## Decisions for the Lead

1. **Publisher model**: T3-curated first (recommended) vs any org
   publishing from day one, with moderation.
2. **Pricing/billing**: none in phase 1 (recommended); if wanted, model
   (per-install, subscription, included) before slice 2, since it changes
   the listing store.
3. **Update policy default**: notify + opt-in only (recommended) vs
   auto-apply unedited resources.
4. **Export authority**: edit/owner on every included definition
   (recommended) vs view access with per-resource consent.
5. **Version source**: published/served versions only (recommended) vs
   allowing draft export for internal packages.
6. **Revoke authority and force**: who revokes, and whether security revoke
   may disable installed triggers/consent (recommended: yes, audited, data
   untouched).
7. **Seed data**: allowed at all in phase 1 (recommended: yes, sample-only,
   off by default, capped) vs schema-only packages.

## Why slice 1 is not in this change

Export touches shared portability contracts. Three choices above (4, 5, and
logical rekeying beside the existing source-id bundle mode) change behaviour
for existing agent/workflow transfer if done carelessly, and the authority
gate is a security boundary that should be reviewed as its own PR with the
adversarial scrub test. The format, gates and file-level plan are specified
above so slice 1 can start immediately once decisions 4 and 5 are confirmed;
everything else can proceed under the recommendations.
