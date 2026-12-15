---
name: artifact-pages
description: "Build polished, reusable Apps, reports and decision tools with a stable published link. Use for audience-focused layout, useful interactions, honest data states and verification of the published result."
category: design
---

# Build something a person can use again

An App has a job beyond the current message: compare options, review evidence, explore a dataset, prepare a decision or track work. Identify its audience, primary action and source of truth. Reuse the relevant existing App when updating the same deliverable; preserve the user's content and edits.

## React is the default path where the builder is enabled

The page contract in your instructions says which path this deployment defaults to. Where it says React is the default, publish a React artifact app: `publish_artifact` with a `project` file map built from `templates/react-app/` (`src/App.tsx` default-exporting the app, `src/index.css`, components under `src/components/ui/`, `artifact.json` naming `react-shadcn@1`). The platform builds it server-side (Tailwind + shadcn template) and serves the built document in the same sandbox under the same link, with the same bindings and actions. A build or validation failure returns structured errors and publishes nothing: fix and republish. HTML is the explicit fallback there: pass `format="html"` only when the person asked for an HTML page, and keep updating an existing HTML page as HTML. Where the contract says HTML (builder not enabled), publish an HTML page on the kit and do not attempt a React project - it would be refused as builder-disabled; the HTML templates below are deprecated for new work and kept so existing pages keep rendering.

Imports only from `react`, `react-dom`, `lucide-react`, the template's shadcn dependencies (`class-variance-authority`, `clsx`, `tailwind-merge`, `@radix-ui/*`) and relative files under `src/`. No `package.json`, no URLs, no fetch: data arrives through the bindings bridge. Anything else is rejected at publish with the allowed list.

## The standard, enforced at publish

- Layout and look come from Tailwind utilities and components. No custom CSS: no extra stylesheet, no selector of your own in `src/index.css` (theme tokens only), no `<style>` block, no inline `style` that sets the look. Inline style is for run-time values only: a bar width, a position, a transform, an animation delay.
- The one exception is a brand or design the person supplied: declare `"brand": true` in `artifact.json` and keep the custom CSS scoped to that brand. Genre is not an exception - a lesson, game or story uses the same components with a deliberate composition.
- Compose from the template first: shadcn-pattern `button`, `card`, `badge`, `input`, `table`, `alert`, `tabs`, plus the vendored Arc UI free MIT components under `src/components/ui/arc/` (`ArcButton`, `ArcBadge`, `ArcSkeleton`). Add a component as source under `src/components/ui/` rather than styling at call sites. `references/react-components.md` is the catalogue and the pattern rules.
- No helper text. Labels, values and state carry the interface; do not add taglines, explanations of the controls, or paragraphs describing what the reader can see. Structure over explanation: if a control needs a sentence, rename it or regroup it.
- Every visible control works and shows what changed. Loading, empty, error and success states where the data or action needs them; filter and reset reversible; keyboard focus visible; the main action discoverable on a phone. A form that cannot submit to a supported action states its local-only behaviour in its label or result, not in helper text.
- Motion is calm and optional: transitions and press feedback only, always behind `motion-safe:` so `prefers-reduced-motion` turns them off.
- Answer first. The headline states the conclusion or the current state; controls sit beside their consequences; totals reconcile with the visible subset. Sources, units, dates and uncertainty where they affect a decision. Label example data. A chart needs an appropriate scale and a readable alternative.

Current tool contracts are the runtime authority. The active publishing tool defines the supported file/input format, local libraries, data bindings and actions. For live data, handle unavailable and truncated responses explicitly. Treat record text as text, not markup. Sharing exposes only the intended data to the intended audience.

For a requested PDF, publish the final app and use `export_artifact` when available; inspect its actual pages. Do not substitute a renamed file for an export.

Read only the resource needed for this task:

- `templates/react-app/`: the React template. `src/App.tsx` is the default shape (answer, filter, table); `patterns/dashboard.tsx`, `patterns/report.tsx`, `patterns/decision.tsx` and `patterns/records.tsx` are copy-in starting points for those jobs. For progress, trends or a dashboard (including “Show team progress this week”), read both `templates/react-app/patterns/dashboard.tsx` and `templates/react-app/src/components/ui/dashboard-charts.tsx` in full. Use the pattern as `src/App.tsx` and include the chart module at `src/components/ui/dashboard-charts.tsx` alongside its template dependencies. For team progress, copy the pattern intact and change only its report input, source and heading to match the request. Keep the four metrics, calendar gap handling, status filters, stacked daily counts, team totals and full-row daily completions line. Show closing inventory separately in the metric. Do not rewrite the aggregation or add another plot. For other dashboard jobs, adapt the pattern to the measures available. Replace all example values and the finding with authorized data; never infer a missing trend, comparison or total. Include units, period and source. State loading, unavailable, truncated and empty data; do not join across missing observations or treat them as zero. Link each chart to its exact-value table. Use only compatible series and preserve existing permissions and bindings.
- `references/react-components.md`: component catalogue, Arc UI registry entries, composition patterns, and the Effect UI behaviour patterns adopted without its framework.
- `references/app-design-playbook.md`: layout selection and typography. Its kit-class directions apply to the deprecated HTML path.
- `references/runtime-and-verification.md`: supported execution patterns and a publish/phone/keyboard checklist.
- Deprecated HTML path, only when the builder is disabled or updating an existing HTML page: `templates/report.html`, `templates/analytics-dashboard.html`, `templates/records-list.html` (kit 4), and `templates/editorial-brief.html`, `templates/decision-workbench.html`, `templates/component-studio.html`, `templates/slide-deck.html` with `references/design-recipes.md`, `references/ui-components.md` and `references/styles-and-deliverables.md`. Existing HTML artifacts render, share and export unchanged; do not start new work from these templates.

After publishing, `preview_artifact` draws a React app desktop and phone, light and dark; inspect all four, exercise the primary interaction, and check success and refusal states for real bindings or actions before calling it verified. `read_artifact` returns the project JSON, so edits round-trip. Deliver the real link and explain what can be tried; report any unverified part precisely.
