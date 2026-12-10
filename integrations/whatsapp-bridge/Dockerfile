# SPDX-License-Identifier: GPL-3.0-only
# Supply reviewed immutable image references as build arguments.
ARG BUN_IMAGE
ARG NODE_IMAGE
FROM ${BUN_IMAGE} AS bun
FROM ${NODE_IMAGE} AS bridge

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 bridge \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin bridge

COPY --from=bun /usr/local/bin/bun /usr/local/bin/bun
WORKDIR /app
COPY integrations/whatsapp-bridge/package.json integrations/whatsapp-bridge/bun.lock ./
RUN test "$(node -p 'process.versions.node.split(".")[0]')" = 24 \
    && test "$(bun --version)" = 1.4.5 \
    && bun install --production --frozen-lockfile
COPY integrations/whatsapp-bridge/ ./

USER bridge:bridge
CMD ["python3", "process_ownership.py", "exec", "node", "--import", "./quiet.ts", "server.ts"]
