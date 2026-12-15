// Synthetic example for "Show team progress this week". Copy to src/App.tsx
// and copy dashboard-charts.tsx into src/components/ui/. Replace every example
// value and the finding with authorized data; unknown values stay unknown.
import { Card, CardContent, CardHeader, CardTitle } from "./components/ui/card";
import { StackedBars, ValueChart } from "./components/ui/dashboard-charts";

const daily: { label: string; values: (number | null)[]; inProgress: number | null }[] = [
  { label: "Mon", values: [2, 2, 2], inProgress: 4 },
  { label: "Tue", values: [3, 3, 2], inProgress: 3 },
  { label: "Wed", values: [4, 3, 3], inProgress: 4 },
  { label: "Thu", values: [5, 4, 3], inProgress: 3 },
  { label: "Fri", values: [6, 4, 2], inProgress: 4 },
];
const names = ["North", "South", "West"];
const sumKnown = (values: (number | null | undefined)[]): number | null =>
  values.length && values.every((value) => value != null && Number.isFinite(value) && value >= 0)
    ? values.reduce<number>((sum, value) => sum + (value ?? 0), 0) : null;
const teams = names.map((label, index) => ({ label, value: sumKnown(daily.map((day) => day.values[index])) }));
const trend = daily.map((day) => ({ label: day.label, value: day.values.length === names.length ? sumKnown(day.values) : null }));
const completed = sumKnown(trend.map((day) => day.value));
const last = daily.at(-1);
const period = daily.length ? `${daily[0].label}–${last?.label}` : "Period unavailable";
const metrics = [
  { label: "Completed in period", value: completed === null ? "Unavailable" : `${completed} items` },
  { label: "In progress at last close", value: last?.inProgress == null ? "Unavailable" : `${last.inProgress} items` },
  { label: "Teams reporting", value: daily.length && teams.every((team) => team.value !== null) ? `${names.length} teams` : "Unavailable" },
  { label: "Days reported", value: `${daily.length} days` },
];

export default function Dashboard() {
  return <main className="mx-auto flex max-w-6xl flex-col gap-6 p-4 sm:p-6">
    <header><p className="text-sm text-muted-foreground">Synthetic example · {period}</p><h1 className="text-2xl font-semibold tracking-tight">Team progress · {period}</h1><p className="mt-2 text-sm text-muted-foreground">{completed === null ? "No progress data available." : `The teams completed ${completed} items in this period.`}</p></header>
    <section aria-label="Key metrics" className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">{metrics.map((metric) => <Card key={metric.label}><CardHeader><CardTitle className="text-sm font-medium">{metric.label}</CardTitle></CardHeader><CardContent className="text-2xl font-semibold tabular-nums">{metric.value}</CardContent></Card>)}</section>
    <section className="grid gap-4 lg:grid-cols-2" aria-label="Progress details">
      <Card><CardHeader><CardTitle>Completed by day and team</CardTitle></CardHeader><CardContent><StackedBars rows={daily} series={names} tableId="daily-values" /></CardContent></Card>
      <Card><CardHeader><CardTitle>Completed by team</CardTitle></CardHeader><CardContent><ValueChart rows={teams} tableId="team-values" variant="bar" unit="items" /></CardContent></Card>
      <Card className="lg:col-span-2"><CardHeader><CardTitle>Daily completions</CardTitle></CardHeader><CardContent><ValueChart rows={trend} tableId="trend-values" variant="line" unit="Completed items" /></CardContent></Card>
    </section>
    <footer className="text-sm text-muted-foreground">Synthetic example data; no earlier period supplied.</footer>
  </main>;
}
