# The existing frontend image owns /help; build both from repository sources.
FROM python:3.15-slim AS help
WORKDIR /src
COPY deploy/help/requirements.txt /tmp/help-requirements.txt
RUN pip install --no-cache-dir -r /tmp/help-requirements.txt
COPY mkdocs.yml CHANGELOG.md llms.txt LICENSE NOTICE ./
COPY docs ./docs
COPY scripts ./scripts
COPY backend/app ./backend/app
RUN python scripts/build_frontend_help.py --site-dir /site --report /tmp/help-links.json

FROM oven/bun:1@sha256:3aa040e5445efa09d75bb428a64ba50db13e2b3ac9b6b0c7f145615f62b2ee18 AS base

# Install dependencies only when needed
FROM base AS deps
WORKDIR /app

# Copy package files (bun.lock is the current text lockfile; bun.lockb is the
# legacy binary one — match both so --frozen-lockfile has a lockfile to use).
COPY frontend/package.json frontend/bun.lock* ./
COPY frontend/patches ./patches

# Install dependencies
RUN bun install --frozen-lockfile

# Rebuild the source code only when needed
FROM base AS builder
WORKDIR /app

COPY --from=deps /app/node_modules ./node_modules
COPY frontend/ .
COPY --from=help /site ./public/help

# No build arguments: the public URLs and limits the browser needs are runtime
# environment, read on every request, so one image serves every deployment
# (see src/lib/public-config.ts).

# Build the application
ENV NEXT_TELEMETRY_DISABLED=1
RUN bun run build:prepared

# Every package's own licence file, kept under the package's path, a NOTICE and
# the licence text for a package that publishes none, and this image's NOTICE and
# the fonts' OFL. The standalone output traces JavaScript and `package.json` only,
# so without this the runner would ship MIT and LGPL code with none of the notices
# those licences require (docs/licenses.md). The index of what is here is
# THIRD_PARTY_NOTICES.md in the repository, which this build context does not see.
RUN bun run collect:licenses /app/licenses

# Production image
FROM base AS runner
WORKDIR /app

ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1

RUN useradd --system --uid 1001 nextjs

COPY --from=builder --chown=nextjs:bun /app/public ./public
COPY --from=builder --chown=nextjs:bun /app/.next/standalone ./
COPY --from=builder --chown=nextjs:bun /app/.next/static ./.next/static
COPY --from=builder --chown=nextjs:bun /app/licenses ./licenses

USER nextjs

EXPOSE 3000

ENV PORT=3000
ENV HOSTNAME="0.0.0.0"

CMD ["bun", "server.js"]
