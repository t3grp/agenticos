import type { ReactNode } from "react";

export type Team = { label: string; status?: string; index: number };
type Point = { label: string; value: number | null };
type Day = { label: string; values: (number | null)[] };

const colors = [
  "text-blue-700 dark:text-blue-300",
  "text-teal-700 dark:text-teal-300",
  "text-violet-700 dark:text-violet-300",
];
const shapes = ["rounded-full", "rounded-sm", "rotate-45"];
const color = (index: number) => colors[index] ?? "text-foreground";
const display = (value: number | null) => value ?? "Unknown";

function Label({ team }: { team: Team }) {
  return <span className={`inline-flex min-w-0 items-center gap-2 font-medium ${color(team.index)}`}>
    <span aria-hidden="true" className={`size-2 shrink-0 bg-current ${shapes[team.index] ?? ""}`} />
    <span className="min-w-0 wrap-anywhere">{team.label}</span>
  </span>;
}

function Values({ id, title, columns, rows }: {
  id: string; title: string; columns: string[]; rows: (string | number)[][];
}) {
  return <details id={id} className="mt-4 border-t border-border pt-3 text-sm">
    <summary className="cursor-pointer font-medium focus-visible:ring-2 focus-visible:ring-ring">{title}</summary>
    <div className="overflow-x-auto" tabIndex={0} role="region" aria-label={title}>
      <table className="mt-2 w-full text-right tabular-nums">
        <caption className="sr-only">{title}</caption>
        <thead><tr>{columns.map((name, i) =>
          <th key={i} scope="col" className="min-w-16 max-w-40 px-1 py-2 wrap-anywhere first:text-left">{name}</th>
        )}</tr></thead>
        <tbody>{rows.map(([name, ...values], i) => <tr key={i} className="border-t border-border">
          <th scope="row" className="max-w-40 px-1 py-2 text-left font-medium wrap-anywhere">{name}</th>
          {values.map((value, j) => <td key={j} className="px-1 wrap-anywhere">{value}</td>)}
        </tr>)}</tbody>
      </table>
    </div>
  </details>;
}

// Both marks and labels occupy the centers of equal calendar slots.
const center = (i: number, count: number) => `${100 * (i + 0.5) / count}%`;
const top = (value: number, max: number) => `${100 - 100 * value / max}%`;

function Plot({ points, max, title, tableId, children }: {
  points: Point[]; max: number; title: string; tableId: string; children: ReactNode;
}) {
  return <div role="img" aria-label={title} aria-describedby={tableId} className="mt-3 grid grid-cols-[auto_1fr] gap-x-2 text-xs text-muted-foreground tabular-nums">
    <div className="flex h-40 flex-col justify-between text-right leading-none">
      <span className="-translate-y-1/2">{max}</span><span>{max / 2}</span><span className="translate-y-1/2">0</span>
    </div>
    <div className="relative h-40">
      {[0, 50, 100].map(tick => <div key={tick} className="absolute w-full border-t border-border" style={{ top: `${tick}%` }} />)}
      {children}
    </div>
    <div className="col-start-2 mt-3 flex text-center">
      {points.map((p, i) => <span key={i} className="min-w-0 flex-1 px-0.5 wrap-anywhere">{p.label}</span>)}
    </div>
  </div>;
}

export function DailyChart({ days, teams, points, tableId, stacked = false }: {
  days: Day[]; teams: Team[]; points: Point[]; tableId: string; stacked?: boolean;
}) {
  const known = points.flatMap(p => p.value === null ? [] : [p.value]);
  const max = Math.max(2, 2 * Math.ceil(known.reduce((a, b) => Math.max(a, b), 0) / 2));
  const title = stacked ? "Daily completions by team" : "Daily completions";
  const draw = points.length <= 7 && (!stacked || teams.every(team => team.index < colors.length));
  return <>
    {!known.length ? <p className="text-sm text-muted-foreground">No complete daily totals.</p> :
      !draw ? <p className="text-sm text-muted-foreground">See daily values for the full breakdown.</p> :
      <Plot points={points} max={max} title={title} tableId={tableId}>
        {stacked ? <div className="absolute inset-0 flex">
          {days.map((day, i) => <div key={i} className="flex min-w-0 flex-1 flex-col-reverse items-center">
            {points[i].value === null ? <span>?</span> : points[i].value === 0 ? <span>0</span> :
              teams.map((team, j) => <div key={j}
                className={`flex w-3/5 max-w-16 items-center justify-center overflow-hidden bg-current ${color(team.index)}`}
                style={{ height: `${100 * (day.values[j] ?? 0) / max}%` }}>
                {(day.values[j] ?? 0) * 160 >= max * 16 && String(day.values[j]).length <= 2 &&
                  <span className="font-semibold text-card">{day.values[j]}</span>}
              </div>)}
          </div>)}
        </div> : <svg className="absolute inset-0 h-full w-full overflow-visible text-foreground">
          {points.map(({ value }, i) => {
            const previous = points[i - 1]?.value;
            return value === null || previous == null ? null :
              <line key={i} x1={center(i - 1, points.length)} y1={top(previous, max)}
                x2={center(i, points.length)} y2={top(value, max)} stroke="currentColor" strokeWidth={2} />;
          })}
          {points.map(({ value }, i) => value === null ? null :
            <circle key={i} cx={center(i, points.length)} cy={top(value, max)} r={5}
              className="fill-current stroke-card" strokeWidth={2} />)}
        </svg>}
      </Plot>}
    {stacked && draw && <div className="mt-4 flex flex-wrap gap-4 text-sm">
      {teams.map(team => <Label key={team.index} team={team} />)}
    </div>}
    <Values id={tableId} title={title + " · exact values"}
      columns={["Day", ...(stacked ? teams.map(t => t.label) : []), "Total"]}
      rows={points.map((p, i) => [p.label, ...(stacked ? days[i].values.map(display) : []), display(p.value)])} />
  </>;
}

export function TeamChart({ teams }: { teams: (Team & Point)[] }) {
  const max = teams.reduce((m, t) => Math.max(m, t.value ?? 0), 1);
  return <>
    <div className="space-y-4 text-sm">
      {teams.map(team => <div key={team.index}>
        <div className="mb-1.5 flex items-center gap-2">
          <Label team={team} />
          {team.status && <span className="text-xs text-muted-foreground wrap-anywhere">{team.status}</span>}
          <strong className="ml-auto tabular-nums">{display(team.value)}</strong>
        </div>
        <div className="h-3 overflow-hidden rounded-sm bg-muted" aria-hidden="true">
          <div className={`h-full bg-current ${color(team.index)}`} style={{ width: `${100 * (team.value ?? 0) / max}%` }} />
        </div>
      </div>)}
      <div className="flex justify-between text-xs text-muted-foreground"><span>0</span><span>{max} items</span></div>
    </div>
    <Values id="team-values" title="Team totals · exact values" columns={["Team", "Status", "Completed"]}
      rows={teams.map(t => [t.label, t.status ?? "Unknown", display(t.value)])} />
  </>;
}
