# Artifact React apps (issue #411)

Status: slice 4 — skill/templates rewrite and Arc UI registry. Builder still off by default.
Lead direction (2026-12-12): artifacts like Claude artifacts. The agent
writes a React app (TSX, multi-file project); the platform builds it and
serves it sandboxed. Not a single static HTML file.

## Audit: why current artifacts look bad

Evidence-scored (critic ladder: start at 3/10, score dimensions, two rounds).
Round 1 scores the system as shipped; round 2 is the target after the slices
below. The kit critic's render scores are recorded in the PR for this slice.

| Dimension | Now | Target | Evidence |
|---|---|---|---|
| Enforcement | 3 | 8 | Lint is warn-only and post-publish (`artifact_lint.py`: "it never refuses a page"); off-kit classes, inline style, `<style>` and external URLs are not checked. A deliberately bad page (CDN Tailwind + React, gradient `<style>`, hot-pink inline style) draws exactly one warning. |
| Agent guidance | 4 | 8 | Three contradictory voices: `PAGE_CONTRACT` bans custom CSS, the `publish_artifact` docstring invites "a deliberate visual direction… Custom CSS… are supported", the skill allows it by genre. 4 of 7 templates use no kit at all. |
| Component ceiling | 4 | 9 | Kit 4 is competent (shadcn-like oklch tokens, AA-checked, dark mode) but a fixed class vocabulary: no composition, no stateful components, no motion system. Agents trained on React/Tailwind/shadcn cannot use what they know. |
| Versioning / back-compat | 9 | 9 | Immutable versioned kit files, all served, superset tests. Keep this property. |
| Preview loop | 5 | 8 | Screenshot + lint exist but optional, post-publish, desktop only. |

Verdict: **not primarily agents ignoring the kit.** The system licenses
bypass in its own tool text, ships majority-custom templates, enforces
nothing at publish, and caps quality at a static class kit. Fixing guidance
alone would still leave the ceiling Baron rejected.

## Design

### Project format

An artifact app is a multi-file project, submitted as a file map:

```
src/App.tsx            entry, default-exports the root component
src/components/ui/*    shadcn-style components the agent may add/edit
src/lib/*              helpers
src/index.css          Tailwind entry (@import "tailwindcss"; theme tokens)
artifact.json          { "title": ..., "template": "react-shadcn@1" }
```

Rules (validated in `app/services/artifact_project.py`, slice 1):

- Paths are relative, under `src/` (plus `artifact.json`), `.ts/.tsx/.css`
  only, bounded file count and total size.
- Imports: relative paths, the template allowlist (`react`, `react-dom`,
  `lucide-react`, shadcn dependencies pinned in the template such as
  `class-variance-authority`, `clsx`, `tailwind-merge`, Radix primitives),
  and registry components installed into `src/components/ui/` as source.
  Anything else is rejected at publish with the allowed list in the message.
  No URLs, no `node:` builtins, no filesystem/network APIs at build time.
- No `package.json` from the agent: dependencies are the template's, pinned
  and preinstalled in the builder image. This is the supply-chain boundary.

### Build

Server-side, in a dedicated builder (not the API process):

- **Bun build** (esbuild-class bundler, already the console's runtime) for
  TSX → one minified JS bundle; **Tailwind CSS v4** (`@tailwindcss/cli` or
  PostCSS, already in the frontend stack) compiles utilities + theme.
  Vite is rejected for artifacts: dev-server/HMR machinery and plugin surface
  buy nothing for a one-shot bundle and widen the attack surface. esbuild
  alone cannot compile Tailwind; Bun + Tailwind CLI is two pinned binaries.
- Spike (2026-12-12, this machine): two-module TSX app bundled in 45 ms,
  0.54 KB minified with React external. Budget: build timeout 30 s, memory
  cap, no network, read-only template `node_modules`, writable temp dir only.
- Output: one HTML document with inlined CSS + JS (React included), so the
  existing artifact content route, CSP and export path serve it unchanged.
  Cache by hash of (source files, template version, builder version);
  identical republish is a cache hit. Build errors return to the model in
  the publish result, structured (file, line, message), and nothing is
  published on failure — unlike today's warn-after-publish lint.
- Type checking (`tsc --noEmit`) is a publish check, not a build blocker
  decision for slice 2: measure its cost first; bundling strips types.

### Sandbox serving (explicit, before any serving code)

Reuse the current isolation, which is already strong
(`app/services/artifact.py: content_security_policy`):

- Opaque origin: `sandbox allow-scripts allow-modals`, **no**
  `allow-same-origin` — no console cookies, storage or DOM.
- `default-src 'none'`, `connect-src 'none'`, script/style inline or the
  deployment library path only, images `data:`/`blob:` (plus tile proxy),
  `form-action 'none'`, `frame-src 'none'`, `frame-ancestors` = console
  (plus approved embed origins for public links).
- Data access only through the existing bindings bridge (`agenticos.onData`
  / actions), with the same consent model: page and data travel together,
  audience served the consented version. The React app gets a typed
  `useArtifactData()` wrapper over the same bridge; it never sees tokens.
- Links ask the parent; no popups. Public links and embeds keep the
  existing origin rules. Export (PDF) renders the built document through
  the existing renderer.
- Build-time is the new attack surface, not run-time: untrusted TSX is
  parsed/bundled, never executed, in a network-less, resource-capped
  builder with a pinned dependency set. No install scripts, no agent
  `package.json`, no build plugins from the project.

### Component standard

- Template `react-shadcn@1`: Tailwind v4 + shadcn tokens (console-aligned
  neutrals, ink primary, light/dark via `prefers-color-scheme` plus a
  `dark` class the bridge can set), core shadcn components as source in
  `src/components/ui/` (button, card, input, table, badge, dialog, tabs,
  alert, skeleton, …), Lucide icons.
- **Arc UI**: free MIT components installable through the shadcn registry
  model — vendored into the template registry as source with attribution in
  `licenses/components.toml` + `NOTICE`, per component. Arc UI Pro is out
  until Baron makes a licence call. Motion components must honour
  `prefers-reduced-motion`.
- **Effect UI** (ui.effect.website): public preview, unstable APIs, its own
  Elm-architecture framework. Evaluated as a behaviour/pattern source only
  (headless disclosure, dialog, tabs shapes). No runtime dependency without
  an explicit Lead call; adopting its framework would fork the artifact
  runtime away from the React/shadcn standard agents already know.
- Enforcement: import allowlist + build gate (above), template-first skill
  guidance, preview renders the built app at desktop and phone widths in
  light and dark before publish is called done.

### Migration / coexistence

- New media type for versions: `application/vnd.agenticos.react-app+json`
  (source project stored; built HTML derived and cached). Existing
  `text/html` / `text/markdown` versions render, share and export exactly
  as today; an artifact may gain a React version later without breaking
  its link, grants or consent state.
- Serving route, stable link, versioning, grants, public links: unchanged.
  The content route serves built HTML for React versions under the same CSP.
- The ao-* kit stays served for existing pages; new pages default to React
  once slice 3 lands. No forced migration of published artifacts.

## Slices

1. **This slice**: audit + design + project-format validator
   (`artifact_project.py`) + React template in the artifact-pages skill.
   No serving, no build in production paths.
2. Builder service (this slice): `artifact_builder.py` builds a validated
   project with Bun + the Tailwind v4 CLI against the pinned template in
   `integrations/artifact-builder/`, caches by source/template/builder
   hash, caps time/CPU/memory/output, scrubs the subprocess environment,
   and returns structured build errors. Behind
   `ARTIFACT_REACT_BUILDER_ENABLED` (off by default); synthetic projects
   only. Network isolation is a deployment property: enable only where
   the builder subprocesses have no network.
3. Publish path (this slice): `publish_artifact` accepts a project
   (`project` file map, or JSON `content` with `format="react"`), builds
   it only when `ARTIFACT_REACT_BUILDER_ENABLED` is on, and stores source
   + built HTML as one envelope version of media type
   `application/vnd.agenticos.react-app+json`. Build errors return
   structured to the model and nothing publishes. Serving, grants, public
   links and export reuse the existing paths on the built document;
   `read_artifact` returns the source project; preview draws desktop and
   phone in light and dark. Deployment wiring is
   `docker-compose.artifact-builder.yml` (profile `artifact-builder`): a
   network-less init service copies the pinned template and bun into a
   shared volume the API and worker mount read-only. The flag stays off
   until the operator accepts the enablement conditions in
   `docs/configuration.md` - in particular that builder subprocesses run
   in the API/worker containers, so those containers' egress is the
   builder's network unless the deployment blocks it.
4. Skill/templates rewrite (this slice): the `artifact-pages` skill teaches
   React apps as the default path (Tailwind + shadcn baseline, component
   patterns, no helper text), the template carries shadcn-pattern components
   plus three vendored Arc UI free MIT components (`ArcButton`, `ArcBadge`,
   `ArcSkeleton`, adapted from Motion/CSS modules to utilities and
   `motion-safe:` transitions, attribution in `licenses/components.toml`
   and `NOTICE`, no Pro components), Effect UI behaviour patterns are
   documented without its framework, the HTML templates are deprecated for
   new work (rendering unchanged), and the three guidance voices say one
   thing: no custom CSS in any genre unless a supplied brand is declared.
   Enforcement moves with it: the project validator refuses custom CSS in
   the React path at publish (extra stylesheet, own selectors, `<style>`,
   look-setting inline style), with the declared-brand exception; the HTML
   lint stays warn-only so existing pages keep publishing.
5. Rollout: default new artifacts to React, old HTML path kept; measure
   build time/cost and design quality against the audit scores.

## Risks / decisions for the Lead

- Sandbox: run-time isolation is proven; build-time needs the builder
  hardening in slice 2 reviewed before it serves real projects.
- Build cost: bundle is tens of ms; Tailwind + typecheck dominate. Cache
  hit rate and builder sizing are slice 2 measurements, not assumptions.
- Arc UI Pro: licence call, out of scope until made.
- Effect UI: preview/unstable; pattern source only unless Lead directs
  otherwise.
- Template dependency updates are a supply-chain process (pin, review,
  bump template version), owned like the artifact library set.
