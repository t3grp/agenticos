# T3OS rebrand inventory (#358)

Status: first slice landed with this note; the rest is sequenced below.
Counts measured on `t3` at `1533ffc37` with `git grep -i agenticos`:
1,900 files, 13,007 matching lines (`AgenticOS` 5,696 lines,
`agenticos` 7,514, `AGENTICOS` 530; a line can carry two spellings).
This is a fork of upstream AgenticOS (see `T3_FORK.md`): every upstream
sync re-imports the old name, so each category below also needs a
sync-time rule, not just a one-off rename.

## Rename now (done in the first slice)

User-visible branding with no identifier or compatibility impact:

- Built-in product name constants, the single source most surfaces
  resolve through: `APP_NAME` (`frontend/src/lib/constants.ts`),
  `PRODUCT_NAME` and the `PROJECT_NAME` default
  (`backend/app/core/config.py`). This covers the console title,
  sidebar, login, onboarding, PWA manifest, SEO/OG metadata, email
  `app_name`, notification copy, the FastAPI title, the health
  `service` field, MCP `clientInfo` name and the Teams package name.
  A deployment that set its own name (Admin → Settings → Identity, or
  the `PROJECT_NAME` environment variable) is unaffected.
- Console copy: 86 occurrences in `frontend/messages/en.json`
  (the console is English-only in this fork), keeping
  `window.AgenticOSContext` (an embed API identifier) and the shared
  attribution badge, which credits and links upstream.
- Display labels derived from the platform MCP tool prefix
  (`agenticos_*`, kept): approval prompts, tool steps and
  notification action names now read "T3OS".
- Service-worker notification fallback title, MCP app host name,
  the VS Code MCP key prompt label, and the Slack app manifest
  display name for newly created Slack apps.
- Already T3OS before this slice: the help site name
  (`site_name: T3OS Help` in `mkdocs.yml`).

## Rename with migration (not in this slice)

Each needs its own change with a compatibility path:

- **Published English docs and README** (~205 files, ~1,905 lines in
  `docs/`; `README.md` 75 lines). Editing an English page makes its
  `.pl.md`/`.de.md`/`.es.md` siblings stale and
  `scripts/check_docs_i18n.py` gates on it, so this is one change
  that renames the English text and re-stamps or retranslates the
  siblings (343 translated files, 4,960 lines; excluded here per
  fork policy). Decide first how upstream references read: the
  product is T3OS, the upstream project stays AgenticOS.
- **Starter agent display name** (`name: AgenticOS` in
  `backend/app/core/catalog/agent_templates/general/agenticos/AGENT.md`).
  Existing organizations hold a database row under the old name, and
  `shipped_agents.starter()` falls back to `slugify(template.name)`,
  so renaming the template alone breaks the legacy-slug lookup.
  Needs a data migration or a dual-slug fallback, plus the
  `agenticos` handle decision below.
- **Desktop and mobile apps** (desktop 77 files/515 lines, mobile
  66/312): bundle IDs, product names, deep-link scheme
  (`agenticos://`, ~97 occurrences), update feeds, signing and
  store listings. Renaming the installed app is a release event,
  not a string change. Console copy already says "T3OS desktop
  app"; until the binaries rename, that copy runs ahead of the
  installed name.
- **Environment variables** (`AGENTICOS_*`, ~1,438 occurrences in
  369 files): accept `T3OS_*` aliases first, warn on the old
  spelling, drop it a release later. Compose files, deploy docs
  and operator `.env` files all carry them.
- **Browser storage and cookies** (localStorage keys ~32 lines,
  cookie names ~112 lines): renaming logs people out or resets
  preferences unless the old key is read once and migrated.
- **Catalog content** (`backend/app/core/catalog`, 61 files/341
  lines: the `agenticos-guide` skill, shipped skills, artifact
  libraries `agenticos-N.css/js`): skill names and artifact kit
  URLs are referenced by installed copies and published artifacts;
  rename the prose first, keep the slugs and versioned filenames.
- **Generated files** (~91 files/295 lines: `emails/compiled/`,
  `mobile/src-tauri/gen/`, `logo.generated.ts`): regenerate from
  their sources after the source renames; never hand-edit. The
  email footer ("AgenticOS is open source", linking upstream) is
  attribution and stays until the Lead decides otherwise.
- **Logo and mark**: `logo.generated.ts` and the favicon/apple-icon
  routes still draw the upstream mark with `aria-label="AgenticOS"`.
  Needs a T3OS mark asset, then regeneration.

## Keep for compatibility (rename only with a breaking-change plan)

- Repository and image names: `t3grp/agenticos`, `vstorm-co/agenticos`
  URLs (~2,203 URL/domain occurrences), GHCR image names, compose
  service and volume names.
- Package and CLI names: backend package `agenticos`, the
  `agenticos` console script, `agenticos-frontend`, MCP server
  name `agenticos` and its tool prefix `agenticos_*`
  (~1,239 occurrences), the `/agenticos` chat slash command,
  `AGENTICOS_API_KEY` in users' MCP client configs.
- Embed and widget APIs: `window.AgenticOSContext`,
  `window.agenticos`, `window.AgenticOSInsets`.
- Data defaults: `POSTGRES_DB`/`POSTGRES_USER` `agenticos`, S3
  bucket `agenticos-rag`, `EMAIL_FROM` domain, diagnostics URLs,
  Logfire service name, worker health file path, APNs thread ID,
  user-agent strings other services may allowlist.
- Historical record: `CHANGELOG.md` (441 lines), `NOTICE`,
  `LICENSE`, `THIRD_PARTY_NOTICES.md`, `T3_FORK.md` upstream
  attribution, eval results and dated plans/audits. These describe
  the past; rewriting them falsifies it.
- Code comments and internal identifiers (class, function and file
  names such as `agenticos-attribution.tsx`): no user sees them,
  and renaming churns every upstream sync. Rename opportunistically
  when a file is already being changed for the fork.

## Decisions for the Lead

1. Attribution badge and email footer: keep crediting upstream
   AgenticOS, or rebrand to T3OS and link this fork?
2. Starter agent: rename to T3OS with a data migration, and does
   the `agenticos` handle (slug) stay?
3. Desktop/mobile: is a binary rename (bundle ID, deep link,
   store listing) in scope for #358, or a separate issue?
4. Env vars: introduce `T3OS_*` aliases, or keep `AGENTICOS_*` as
   the permanent operator interface?
5. Docs: rename English docs and re-stamp translations as-is
   (accepting stale branding in pl/de/es), or retranslate?
