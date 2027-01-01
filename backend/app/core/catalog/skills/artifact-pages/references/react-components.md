# React components and patterns

The artifact standard is Tailwind utilities plus components as source. Start
from `templates/react-app/`; copy what the app needs into the project file map
and edit the copies, never the platform template.

## Catalogue

shadcn-pattern components in `src/components/ui/`:

| Component | Use |
| --- | --- |
| `Button` | Actions. One primary per region; variants over call-site styling. |
| `Card`, `CardHeader`, `CardTitle`, `CardContent` | A grouped consequence or record, not decoration around every paragraph. |
| `Badge` | Neutral labels and counts. Status with a tone: `ArcBadge`. |
| `Input` | Text entry with a real label (`aria-label` at minimum). |
| `Table` and parts | Exact values. Number columns `text-right tabular-nums` on `th` and `td`. |
| `Alert`, `AlertTitle`, `AlertDescription` | Empty, error and unavailable states. |
| `Tabs`, `TabsList`, `TabsTrigger`, `TabsContent` | Radix tabs: roving focus and arrow keys from the primitive. |

Vendored Arc UI components in `src/components/ui/arc/`, from the free MIT set
of the shadcn registry at uiarc.dev (no Arc Pro components, ever, without a
licence decision). Each file's header names its registry entry and what was
adapted: Motion and CSS modules became Tailwind utilities and CSS
transitions, so the template carries no extra dependency, and every
animation is `motion-safe:` so `prefers-reduced-motion` disables it.

| Component | Registry entry | Use |
| --- | --- | --- |
| `ArcButton` | `@uiarc/button` | Press feedback, loading that keeps focus and swallows presses. |
| `ArcBadge` | `@uiarc/badge` | Status tones (`neutral`, `success`, `info`, `warning`, `danger`) with dot or icon. |
| `ArcSkeleton` | `@uiarc/skeleton` | Loading placeholder with a finite staggered pulse; crossfades to children when loading ends. |

Adding another free Arc component follows the same route: take the registry
entry, keep only free-tier items, adapt Motion/CSS modules to utilities and
`motion-safe:` transitions, keep the attribution header, and record it in
the platform's `licenses/components.toml` and `NOTICE`. A component that
needs a new package dependency is a template change, not an artifact change.

## Composition patterns

- Answer first: headline, then the state that matters, then controls beside
  their consequences. `templates/react-app/src/App.tsx` is the shape.
- Dashboard: adapt the shadcn dashboard-01 hierarchy with the available components. Lead with the finding and filters, then compact metrics and a full-width trend. Use Table for exact daily values, and pair the stacked bars with a status table containing proportional bars (`patterns/dashboard.tsx`; copy `src/components/ui/dashboard-charts.tsx`). The included dataset is synthetic; replace it with authorized data. Use theme tokens, Lucide icons and the bundled SVG plot. Keep the chart marks in unscaled coordinates and the team colors stable. No external chart or table imports.
  - Build the calendar from the requested period, including absent days. Use unique date keys, one row per day, and mutually exclusive counts in team order. Keep a missing cell null and a reported zero numeric. Never stack closing inventory with completions.
  - Preserve supplied statuses and filters. Keep team order and color stable across filters. Show the final requested close separately when only an all-team snapshot exists. Compare only complete, comparable periods.
  - Replace the example entirely, including the source. For bound data, start in the loading state with an empty report and update via the existing bridge. Never fall back to sample data on failure.
- Report: conclusion, evidence, caveats (`patterns/report.tsx`).
- Decision: criteria beside ranked options, score calculation visible,
  re-ranking immediate and reversible (`patterns/decision.tsx`).
- Records: list drives a detail pane; loading is `ArcSkeleton`, failure is
  `Alert`, empty is a stated result (`patterns/records.tsx`).
- No helper text: rename or regroup a control instead of explaining it.
  Structure carries meaning - grouping, order, labels, values, state.
- Density follows the job: operational views are dense and tabular,
  editorial reports breathe. One composition per job, not one dashboard for
  everything.

## Effect UI patterns, without the framework

Effect UI is a public preview with unstable APIs and its own framework; the
artifact runtime does not depend on it. Adopt its behaviour shapes where
they fit, implemented with Radix primitives and React state:

- Disclosure, dialog and tabs as headless state machines with explicit
  open/closed and selected states, keyboard-complete (Radix already does
  this; do not hand-roll focus traps).
- Every async surface models its states explicitly - loading, empty, error,
  ready - as a discriminated union, never as optional fields that can
  contradict each other.
- Effects stay at the edge: data arrives through the bindings bridge,
  actions go through declared artifact actions, render stays pure.

## Enforcement

Publish refuses, with the reason named: imports outside the allowlist,
custom CSS (extra stylesheet, own selectors in `src/index.css`, `<style>`,
look-setting inline style), and build failures. The brand exception is
declared, not implied: `"brand": true` in `artifact.json` for a brand or
design the person supplied. The HTML path keeps its warn-only lint so
existing pages keep publishing; new work defaults to React.
