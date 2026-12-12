# Changelog

Notable changes to AgenticOS. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html) with one exception:
AgenticOS stays on major version 1, so a change a deployment has to act on ships
in a MINOR release. Read a minor release's notes before upgrading.

Two things are versioned separately from this file and worth knowing about:

- **`SPEC_VERSION`** — the agent spec format, currently **16**. A published agent
  and a client's exported YAML both carry it, so it only ever moves forward with a
  migration that keeps old documents loading. See
  [the spec reference](docs/reference/spec.md).
- **The migration chain** — `backend/alembic/versions/`, squashed to a single
  `0001_baseline` for this first version. Revision ids named below (`0038`,
  `0059`, `0066`) are history: they describe when something changed, not a file
  that still exists. Schema changes are listed here by what they do.

## [Unreleased]

### Added

- **Operators can scope the deployment's own sandbox to named organizations.**
  `SANDBOX_LOCAL_AUTOPROVISION_ORGS` takes a comma-separated list of organization
  ids or slugs; empty keeps today's behaviour for every organization. An
  organization not named gets no auto-created “This deployment's sandbox”
  connection and no copy of the deployment sandbox token in its vault, and
  registers a sandbox of its own instead. Existing connections are left alone.

- **Every table record has a page.** Below its fields, each record in every
  table carries a free-form Markdown body - text, images and video links -
  with the same editor as a rich-text column, no schema change needed. It
  follows the record's own access, keeps its own revision, and stays out of
  list, search and export payloads.

### Upgrading

- Migration `0433_record_page_body` adds the body columns to table records.
  Existing records need no backfill; they read as an empty page.

### Fixed

- **Conversation search now has a time limit.** A slow message search is
  cancelled after four seconds and answers with a clear, retryable timeout
  error instead of waiting without limit and holding its database connection.
