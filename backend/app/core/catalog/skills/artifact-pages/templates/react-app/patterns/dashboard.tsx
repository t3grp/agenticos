// Copy to src/App.tsx. Replace the entire example with supplied or bound data.
import { useState } from "react";
import { ArcButton } from "./components/ui/arc/button";
import { Input } from "./components/ui/input";
import { Card, CardContent, CardHeader, CardTitle } from "./components/ui/card";
import { Badge } from "./components/ui/badge";
import { CalendarDays, CheckCircle2, Clock3, ListFilter, Search, Users } from "lucide-react";
import { DailyChart, TeamChart, DailyValues } from "./components/ui/dashboard-charts";

type Report = {
  source: string;
  calendar: string[]; // Ordered, unique day keys for the requested period, including gaps.
  teams: { label: string; status?: string }[];
  observations: { day: string; values: (number | null)[]; inProgress: number | null }[];
};
const example: Report = {
  source: "Synthetic team data",
  calendar: ["Mon", "Tue", "Wed", "Thu", "Fri"],
  teams: [{ label: "North", status: "On track" }, { label: "South", status: "Watch" }, { label: "West", status: "At risk" }],
  observations: [
    { day: "Mon", values: [2, 2, 2], inProgress: 4 },
    { day: "Tue", values: [3, 3, 2], inProgress: 3 },
    { day: "Wed", values: [4, 3, 3], inProgress: 4 },
    { day: "Thu", values: [5, 4, 3], inProgress: 3 },
    { day: "Fri", values: [6, 4, 2], inProgress: 4 },
  ],
};
const count = (n?: number | null) => n != null && Number.isFinite(n) && n >= 0 ? n : null;
function sumKnown(values: (number | null)[]) {
  if (!values.length || values.includes(null)) return null;
  return values.reduce<number>((sum, value) => sum + (value ?? 0), 0);
}

export default function Dashboard({ report = example, state = "ready" }: {
  report?: Report; state?: "loading" | "unavailable" | "truncated" | "ready";
}) {
  const [query, setQuery] = useState("");
  const [risk, setRisk] = useState(false);
  const [table, setTable] = useState(false);
  if (state !== "ready") {
    const messages = { loading: "Loading team progress…", unavailable: "Team progress unavailable.", truncated: "Incomplete results. Totals unavailable." };
    return <p role="status" className="p-6">{messages[state]}</p>;
  }
  const { calendar, teams, observations, source } = report;
  if (!calendar.length || !teams.length || !observations.length)
    return <p role="status" className="p-6">No team progress reported.</p>;

  const selected = teams.map((team, index) => ({ ...team, index }))
    .filter(team => (!risk || team.status === "At risk") && team.label.toLowerCase().includes(query.trim().toLowerCase()));
  const byDay = new Map(observations.map(row => [row.day, row]));
  const days = calendar.map(label => ({
    label, values: selected.map(team => count(byDay.get(label)?.values[team.index])),
  }));
  const points = days.map(day => ({ label: day.label, value: sumKnown(day.values) }));
  const totals = selected.map((team, i) => ({ ...team, value: sumKnown(days.map(day => day.values[i])) }));
  const completed = sumKnown(points.map(p => p.value));
  const reported = points.filter(p => p.value !== null).length;
  const last = calendar[calendar.length - 1];
  const close = count(byDay.get(last)?.inProgress);
  const period = calendar.length === 1 ? last : `${calendar[0]}–${last}`;
  const metrics = [
    ["Completed", completed ?? "Unknown", "Items in period", CheckCircle2],
    ["In progress", close ?? "Unknown", `${last} close · all teams`, Clock3],
    ["Teams reporting", `${totals.filter(t => t.value !== null).length} / ${selected.length}`, "Full reports", Users],
    ["Days reported", `${reported} / ${days.length}`, "All selected teams", CalendarDays],
  ] as const;
  const chart = { days, points, teams: selected };
  const panel = "min-w-0 rounded-xl shadow-xs";
  const title = "text-base font-semibold tracking-tight";
  return <main className="mx-auto flex max-w-7xl flex-col gap-4 p-4 sm:gap-5 sm:p-8">
    <header className="flex flex-wrap items-end justify-between gap-4">
      <div>
        <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          <Badge variant="outline" className="bg-card"><CalendarDays className="size-3.5" aria-hidden />{period}</Badge>
          {source}
        </div>
        <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">Team progress</h1>
        <p role="status" className="mt-1 text-sm text-muted-foreground">{!selected.length ? "No matching teams." :
          completed === null ? "Daily counts are incomplete. The period total is unknown." :
          `${completed} items completed across ${reported} reported ${reported === 1 ? "day" : "days"}.`}</p>
      </div>
      <div role="search" aria-label="Teams" className="flex w-full flex-wrap gap-2 sm:w-auto">
        <div className="relative min-w-32 flex-1 sm:w-52">
          <Search aria-hidden className="absolute top-2.5 left-3 size-4 text-muted-foreground" />
          <Input type="search" className="rounded-lg pl-9 shadow-xs" aria-label="Filter teams" placeholder="Filter teams"
            value={query} onChange={e => setQuery(e.target.value)} />
        </div>
        {teams.some(t => t.status === "At risk") &&
          <ArcButton variant={risk ? "primary" : "secondary"} className="px-3 shadow-xs" aria-pressed={risk} onClick={() => setRisk(!risk)}>
            <ListFilter aria-hidden />At risk only
          </ArcButton>}
        {(risk || query) && <ArcButton variant="ghost" onClick={() => { setQuery(""); setRisk(false); }}>Reset</ArcButton>}
      </div>
    </header>
    {selected.length > 0 && <>
      <section aria-label="Key metrics" className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {metrics.map(([name, value, context, Icon]) =>
          <Card key={name} className={`${panel} bg-linear-to-t from-primary/5 to-card dark:from-primary/0`}>
            <CardHeader className="flex-row items-center justify-between p-3 pb-0 sm:px-5 sm:pt-4">
              <CardTitle className="text-xs font-medium text-muted-foreground sm:text-sm">{name}</CardTitle>
              <Icon aria-hidden className="size-4 shrink-0 text-muted-foreground" />
            </CardHeader>
            <CardContent className="p-3 pt-1 sm:px-5 sm:pb-4">
              <p className="text-2xl font-semibold tracking-tight tabular-nums wrap-anywhere sm:text-3xl">{value}</p>
              <p className="mt-1 text-xs text-muted-foreground wrap-anywhere">{context}</p>
            </CardContent>
          </Card>)}
      </section>
      <Card className={panel}>
        <CardHeader className="flex-row flex-wrap items-center justify-between gap-2 sm:px-6 sm:pt-5">
          <CardTitle className={title}>Daily completions</CardTitle>
          <div role="group" aria-label="Daily view" className="flex rounded-lg bg-muted p-1">
            {["Trend", "Table"].map((label, i) =>
              <ArcButton key={label} size="sm" variant="ghost" aria-pressed={table === (i === 1)}
                className="min-h-7 rounded-md text-xs aria-pressed:bg-card aria-pressed:text-foreground aria-pressed:shadow-xs"
                onClick={() => setTable(i === 1)}>{label}</ArcButton>)}
          </div>
        </CardHeader>
        <CardContent className="sm:px-6 sm:pb-5">
          {!table && <DailyChart {...chart} />}
          <div className={table ? "" : "sr-only"}><DailyValues {...chart} /></div>
        </CardContent>
      </Card>
      <section className="grid grid-cols-1 gap-4 lg:grid-cols-2" aria-label="Team breakdown">
        <Card className={panel}>
          <CardHeader className="sm:px-6"><CardTitle className={title}>Daily mix by team</CardTitle></CardHeader>
          <CardContent className="sm:px-6"><DailyChart {...chart} stacked /></CardContent>
        </Card>
        <Card className={panel}>
          <CardHeader className="sm:px-6"><CardTitle className={title}>Team performance</CardTitle></CardHeader>
          <CardContent className="sm:px-6"><TeamChart teams={totals} /></CardContent>
        </Card>
      </section>
    </>}
  </main>;
}
