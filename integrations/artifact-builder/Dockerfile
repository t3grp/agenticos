# Pinned template for the React artifact builder (issue #411, slice 2).
#
# This image carries only the template dependencies an artifact project may
# import, at the exact versions in package.json / bun.lock, installed with
# install scripts disabled. docker-compose.artifact-builder.yml runs it
# once, network-less, to copy /template and bun into a shared volume the
# backend mounts read-only. ARTIFACT_REACT_BUILDER_ENABLED stays off
# unless the deployment meets the enablement conditions in
# docs/configuration.md. Untrusted TSX is parsed and bundled, never
# executed; nothing in this image runs project code.
#
# The bun base is the same digest-pinned image the frontend builds with.
FROM oven/bun:1@sha256:3aa040e5445efa09d75bb428a64ba50db13e2b3ac9b6b0c7f145615f62b2ee18

WORKDIR /template
COPY package.json bun.lock ./
RUN bun install --frozen-lockfile --ignore-scripts \
    && rm -rf /root/.bun/install/cache

USER bun
