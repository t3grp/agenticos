# T3OS help in the frontend image

The existing frontend image serves all 154 published English articles, their
assets, search index and generated API reference at `https://os.t3.group/help/`.
This describes the source design; hosting is not live until the owning lead
builds, deploys and verifies it. Translations and excluded internal design,
plan and audit material remain in Git without being published.

Canonical articles use flat `.html` paths, such as `/help/channels.html`.
Directory indexes retain their `index.html` file. MkDocs writes a finite alias
manifest from the actual published HTML files; Next uses it for temporary
redirects from old directory/extensionless URLs and `article/index.html`.
The root `/help` redirects to `/help/index.html`. Existing trailing-slash
normalization runs first; query strings and browser fragments survive the
redirects. Redirecting to the canonical file also gives relative assets the
correct base. Unknown paths receive the fixed help error document with status
404, outside the console layout. No request path selects a filesystem read.

`make docs-build` builds the flat site and audits every static HTML href/src,
including HTML/SVG fragments and the exact alias manifest. The per-reference
report is `build/help-links.json`; unresolved paths/fragments fail the build.
Explicit application-home and external/provenance links remain classified.
The two Trail Supply source templates remain in Git; their rendered demos ship.

Build from repository-root context with `frontend/Dockerfile`. The Python stage
builds and audits help, then the existing Bun stage builds the frontend with
that output at `public/help/`. `frontend/Dockerfile.dockerignore` limits the
context to reviewed inputs and excludes credentials, dependencies, caches and
prebuilt help. No separate help image, registry, port, proxy route or DNS change
is needed. The image continues to serve the frontend on port 3000.
`deploy/help/requirements.txt` pins the direct docs dependencies to the versions
in `backend/uv.lock`. Release execution belongs to the approved Google Cloud
lane; the legacy images workflow's context is updated for compatibility only.

For a frontend development or verification run, build help first:

```bash
uv run --directory backend --group docs mkdocs build -f ../mkdocs.yml --strict --site-dir ../frontend/public/help
uv run --directory backend --group docs python ../scripts/check_help_links.py ../frontend/public/help --flat-aliases --report ../build/help-links.json
```

A missing or invalid alias manifest fails frontend startup/build rather than
silently dropping compatibility links. Do not copy a previous static archive
into an image. The approved builder must use this commit's source.

Only `/help` and `/help/…` bypass locale and console nonce middleware. The help
CSP permits Material/demo inline initialization, local search workers, Google
fonts, Mermaid's named unpkg CDN and public GitHub repository metadata. Console authentication and nonce policy,
API handling, other routes and global slash behavior remain unchanged.
The static header covers dotted assets that do not enter middleware. This
public boundary requires independent review and real runtime/browser proof;
source tests alone do not prove framework route ordering or CSP behavior.

Before release, verify anonymous and stale-locale-cookie requests to root,
flat articles, old aliases, search, assets, LICENSE/NOTICE, nested directory
indexes and unknown paths (including missing dotted assets). Check queries,
fragments, true 404/HEAD behavior, search and Mermaid without CSP errors, and
before/after desktop/mobile screenshots. Prove `/helpful`, `/help-api`, console
login/auth guards and API refusal behavior retain their existing policy.
Native desktop clients need a rebuilt release to receive the new help URL;
installed catalogue skills/templates use their normal update path.

The original Apache-2.0 LICENSE/NOTICE ship with help. Imported articles and
screenshots retain their AgenticOS foundations; the support page identifies
T3OS and upstream attribution. Third-party asset attribution stays alongside
assets. External provider documentation and provenance stay external; named
CDN resources still require network access. Keep the previous frontend image
for rollback and verify help before releasing the updated product links.
