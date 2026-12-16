import { useId, type ReactNode } from "react";
import { ArcBadge } from "./arc/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "./table";

export type Team = { label: string; status?: string; index: number };
type Point = { label: string; value: number | null };
type Day = { label: string; values: (number | null)[] };

const colors = [
  "text-indigo-700 dark:text-indigo-300",
  "text-teal-700 dark:text-teal-300",
  "text-amber-800 dark:text-amber-300",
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

type Daily = { days: Day[]; teams: Team[]; points: Point[] };
const frame = "overflow-hidden rounded-lg border border-border";
const numeric = "px-2 text-right tabular-nums sm:px-4";

export function DailyValues({ days, teams, points }: Daily) {
  return <div id="daily-values" className={frame}>
    <Table className="text-xs sm:text-sm">
      <caption className="sr-only">Completed items by day and team</caption>
      <TableHeader className="bg-muted/70"><TableRow>
        <TableHead scope="col">Day</TableHead>
        {teams.map(t => <TableHead key={t.index} scope="col" className={numeric}>{t.label}</TableHead>)}
        <TableHead scope="col" className={numeric}>Total</TableHead>
      </TableRow></TableHeader>
      <TableBody>{days.map((day, i) => <TableRow key={i}>
        <TableHead scope="row" className="text-foreground">{day.label}</TableHead>
        {day.values.map((n, j) => <TableCell className={numeric} key={j}>{display(n)}</TableCell>)}
        <TableCell className={`${numeric} font-semibold`}>{display(points[i].value)}</TableCell>
      </TableRow>)}</TableBody>
    </Table>
  </div>;
}

// Both marks and labels occupy the centers of equal calendar slots.
const center = (i: number, count: number) => `${100 * (i + 0.5) / count}%`;
const top = (value: number, max: number) => `${100 - 100 * value / max}%`;

function Plot({ points, max, title, stacked, children }: {
  points: Point[]; max: number; title: string; stacked: boolean; children: ReactNode;
}) {
  return <div role="img" aria-label={title} aria-describedby="daily-values" className="mt-6 grid grid-cols-[auto_1fr] gap-x-2 text-xs text-muted-foreground tabular-nums">
    <div className="flex flex-col justify-between text-right leading-none">
      <span className="-translate-y-1/2">{max}</span><span>{max / 2}</span><span className="translate-y-1/2">0</span>
    </div>
    <div className={stacked ? "relative h-40" : "relative h-44 sm:h-56"}>
      {[0, 50, 100].map(tick => <div key={tick} className="absolute w-full border-t border-dashed border-border" style={{ top: `${tick}%` }} />)}
      {children}
    </div>
    <div className="col-start-2 mt-3 flex text-center">
      {points.map((p, i) => <span key={i} className="min-w-0 flex-1 px-0.5 wrap-anywhere">{p.label}</span>)}
    </div>
  </div>;
}

export function DailyChart({ days, teams, points, stacked = false }: Daily & { stacked?: boolean }) {
  const gradient = useId();
  const known = points.flatMap(p => p.value === null ? [] : [p.value]);
  const max = Math.max(2, 2 * Math.ceil(known.reduce((a, b) => Math.max(a, b), 0) / 2));
  const title = stacked ? "Daily completions by team" : "Daily completions";
  const draw = points.length <= 7 && (!stacked || teams.every(team => team.index < colors.length));
  return <>
    {!known.length ? <p className="text-sm text-muted-foreground">No complete daily totals.</p> :
      !draw ? <p className="text-sm text-muted-foreground">Full breakdown available in Table.</p> :
      <Plot points={points} max={max} title={title} stacked={stacked}>
        {stacked ? <div className="absolute inset-0 flex">
          {days.map((day, i) => <div key={i} className="flex min-w-0 flex-1 flex-col-reverse items-center">
            {points[i].value === null ? <span>?</span> : points[i].value === 0 ? <span>0</span> :
              teams.map((team, j) => <div key={j}
                className={`flex w-3/5 max-w-12 items-center first:rounded-b-sm last:rounded-t-sm justify-center overflow-hidden bg-current ${color(team.index)}`}
                style={{ height: `${100 * (day.values[j] ?? 0) / max}%` }}>
                {(day.values[j] ?? 0) * 160 >= max * 16 && String(day.values[j]).length <= 2 &&
                  <span className="font-semibold text-card">{day.values[j]}</span>}
              </div>)}
          </div>)}
        </div> : <svg className="absolute inset-0 h-full w-full overflow-visible text-indigo-600 dark:text-indigo-300">
          <defs>
            <linearGradient id={gradient} x1="0" y1="0" x2="0" y2="100" gradientUnits="userSpaceOnUse">
              <stop stopColor="currentColor" stopOpacity="0.26" />
              <stop offset="100%" stopColor="currentColor" stopOpacity="0.02" />
            </linearGradient>
          </defs>
          {/* Scale only the wash. Strokes and markers stay in CSS pixels. */}
          <svg viewBox="0 0 100 100" preserveAspectRatio="none">
            {points.map(({ value }, i) => {
              const previous = points[i - 1]?.value;
              if (previous == null || value === null) return null;
              const x = 100 * (i - 0.5) / points.length;
              const end = x + 100 / points.length;
              return <polygon key={i} fill={`url(#${gradient})`}
                points={`${x},100 ${x},${100 - previous * 100 / max} ${end},${100 - value * 100 / max} ${end},100`} />;
            })}
          </svg>
          {points.map(({ value }, i) => {
            const previous = points[i - 1]?.value;
            return value === null || previous == null ? null :
              <line key={i} x1={center(i - 1, points.length)} y1={top(previous, max)}
                x2={center(i, points.length)} y2={top(value, max)} stroke="currentColor" strokeWidth={2} />;
          })}
          {points.map(({ value }, i) => value === null ? null :
            <circle key={i} cx={center(i, points.length)} cy={top(value, max)} r={5}
              className="fill-card stroke-current" strokeWidth={2.5} />)}
          {points.map(({ value }, i) => value === null || String(value).length > 4 ? null :
            <text key={i} x={center(i, points.length)} y={top(value, max)} dy="-12" textAnchor="middle"
              className="fill-foreground font-semibold">{value}</text>)}
        </svg>}
      </Plot>}
    {stacked && draw && <div className="mt-4 flex flex-wrap gap-4 text-sm">
      {teams.map(team => <Label key={team.index} team={team} />)}
    </div>}
  </>;
}

export function TeamChart({ teams }: { teams: (Team & Point)[] }) {
  const max = teams.reduce((m, t) => Math.max(m, t.value ?? 0), 1);
  return <div className={frame}>
    <Table className="text-xs sm:text-sm">
      <caption className="sr-only">Team status and completed items</caption>
      <TableHeader className="bg-muted/70"><TableRow>
        <TableHead scope="col">Team</TableHead>
        <TableHead scope="col" className="px-1">Status</TableHead>
        <TableHead scope="col" className={numeric}>Completed</TableHead>
      </TableRow></TableHeader>
      <TableBody>{teams.map(team => <TableRow key={team.index}>
        <TableHead scope="row" className="max-w-40 py-5"><Label team={team} /></TableHead>
        <TableCell className="px-1">
          <ArcBadge dot className="px-2 wrap-anywhere" tone={team.status === "At risk" ? "danger" :
            team.status === "On track" ? "success" : team.status === "Watch" ? "warning" : "neutral"}>
            {team.status || "Unknown"}
          </ArcBadge>
        </TableCell>
        <TableCell className={numeric}>
          <div className="flex items-center justify-end gap-2 font-semibold">
            <div className="h-2 w-full max-w-28 overflow-hidden rounded-full bg-muted" aria-hidden="true">
              <div className={`h-full rounded-full bg-current ${color(team.index)}`}
                style={{ width: `${100 * (team.value ?? 0) / max}%` }} />
            </div>
            {display(team.value)}
          </div>
        </TableCell>
      </TableRow>)}</TableBody>
    </Table>
  </div>;
}
