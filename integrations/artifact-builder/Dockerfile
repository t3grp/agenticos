# Pinned template for the React artifact builder (issue #411, slice 2).
#
# This image carries only the template dependencies an artifact project may
# import, at the exact versions in package.json / bun.lock, installed with
# install scripts disabled. It is not a service yet: slice 3 decides how
# the builder runs. Until then the deployment mounts /template read-only
# where the backend can see it (ARTIFACT_BUILDER_TEMPLATE_DIR=/template)
# and keeps ARTIFACT_REACT_BUILDER_ENABLED off unless the builder process
# has no network access. Untrusted TSX is parsed and bundled, never
# executed; nothing in this image runs project code.
#
# The bun base is the same digest-pinned image the frontend builds with.
FROM oven/bun:1@sha256:3aa040e5445efa09d75bb428a64ba50db13e2b3ac9b6b0c7f145615f62b2ee18

WORKDIR /template
COPY package.json bun.lock ./
RUN bun install --frozen-lockfile --ignore-scripts \
    && rm -rf /root/.bun/install/cache

USER bun
