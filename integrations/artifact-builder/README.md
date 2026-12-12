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

Each Bun/Tailwind subprocess starts through a trusted Python launcher that
applies time, CPU, memory and output limits, closes inherited file descriptors,
and installs a fail-closed seccomp filter denying socket creation, connection,
send, io_uring and cross-process descriptor syscalls. The API and worker remain
on their normal networks; this syscall restriction is defense in depth, not a
network namespace or a complete egress boundary. Keep the builder disabled
until a dedicated `network_mode: none` builder service is deployed. The builder
itself installs and fetches nothing, refuses URL and off-allowlist imports
before any subprocess starts, and scrubs its environment so deployment secrets
are not inherited.

For local development, `bun install --ignore-scripts` in this directory
produces the same template; point `ARTIFACT_BUILDER_TEMPLATE_DIR` at it.
