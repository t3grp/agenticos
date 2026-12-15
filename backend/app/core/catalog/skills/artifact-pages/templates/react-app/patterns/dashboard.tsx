// Copy to src/App.tsx. Replace the entire example with supplied or bound data.
import { useState } from "react";
import { ArcButton } from "./components/ui/arc/button";
import { Input } from "./components/ui/input";
import { Card, CardContent, CardHeader, CardTitle } from "./components/ui/card";
import { DailyChart, TeamChart } from "./components/ui/dashboard-charts";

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
    ["Items completed", completed ?? "Unknown"],
    [`In progress · ${last} close · all teams`, close ?? "Unknown"],
    ["Teams with full reports", `${totals.filter(t => t.value !== null).length} / ${selected.length}`],
    ["Days fully reported", `${reported} / ${days.length}`],
  ] as const;

  return <main className="mx-auto flex max-w-6xl flex-col gap-5 p-4 sm:p-6">
    <header>
      <p className="text-sm text-muted-foreground">{source} · {period}</p>
      <h1 className="mt-1 text-2xl font-semibold tracking-tight">Team progress</h1>
      <p role="status" className="mt-1 text-sm">{!selected.length ? "No matching teams." :
        completed === null ? "Some daily counts are missing. The period total is unknown." :
        `${completed} items completed across ${reported} reported ${reported === 1 ? "day" : "days"}.`}</p>
    </header>
    <div className="flex flex-wrap items-center gap-2">
      <Input type="search" className="min-w-32 max-w-64 flex-1" aria-label="Filter teams" placeholder="Filter teams"
        value={query} onChange={e => setQuery(e.target.value)} />
      {teams.some(t => t.status === "At risk") &&
        <ArcButton variant="secondary" aria-pressed={risk} onClick={() => setRisk(!risk)}>{risk ? "All statuses" : "At risk only"}</ArcButton>}
      {(risk || query) && <ArcButton variant="ghost" onClick={() => { setQuery(""); setRisk(false); }}>Reset</ArcButton>}
    </div>
    {selected.length > 0 && <>
      <section aria-label="Key metrics" className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {metrics.map(([name, value]) => <Card key={name} className="flex flex-col justify-between">
          <CardHeader><CardTitle className="font-medium text-muted-foreground">{name}</CardTitle></CardHeader>
          <CardContent className="text-2xl font-semibold tabular-nums">{value}</CardContent>
        </Card>)}
      </section>
      <section className="grid grid-cols-1 gap-4 lg:grid-cols-2" aria-label="Progress details">
        <Card className="min-w-0"><CardHeader><CardTitle>Completed by day and team</CardTitle></CardHeader>
          <CardContent><DailyChart days={days} teams={selected} points={points} tableId="daily-values" stacked /></CardContent>
        </Card>
        <Card className="min-w-0"><CardHeader><CardTitle>Completed by team</CardTitle></CardHeader>
          <CardContent><TeamChart teams={totals} /></CardContent>
        </Card>
        <Card className="min-w-0 lg:col-span-2"><CardHeader><CardTitle>Daily completions</CardTitle></CardHeader>
          <CardContent><DailyChart days={days} teams={selected} points={points} tableId="trend-values" /></CardContent>
        </Card>
      </section>
    </>}
  </main>;
}
