# React artifact builder template

The pinned dependency set for building React artifact apps (issue #411,
design in `docs/design/artifact-react-apps.md`). An artifact project brings
source only; everything it may import is installed here, at exact versions,
with install scripts disabled. This directory is the supply-chain boundary:
updating a dependency means editing `package.json`, regenerating
`bun.lock`, updating `TEMPLATE_DEPS` in
`backend/app/services/artifact_builder.py` to match, and reviewing the diff
like any other dependency change. The builder refuses a template whose
`package.json` does not match its pins.

## Run it

Compose wiring lives in `docker-compose.artifact-builder.yml` (profile
`artifact-builder`): a network-less init service copies this template and
the bun binary into a shared volume the API and worker mount read-only.
The builder flag stays off until an operator enables it under the
conditions in `docs/configuration.md`. By hand: build the image and mount
`/template` read-only where the backend runs, then set:

```dotenv
ARTIFACT_REACT_BUILDER_ENABLED=true
ARTIFACT_BUILDER_TEMPLATE_DIR=/template
```

Only enable the builder where its subprocesses have no network access.
The builder itself installs and fetches nothing, refuses URL and
off-allowlist imports before any subprocess starts, scrubs its environment
(no deployment secrets are inherited), and caps time, CPU, memory and
output size — but network isolation is a deployment property. Run it as a
non-root user with a read-only template and a writable temp directory only.

For local development, `bun install --ignore-scripts` in this directory
produces the same template; point `ARTIFACT_BUILDER_TEMPLATE_DIR` at it.
