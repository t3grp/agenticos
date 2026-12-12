import { useMemo, useState } from "react";
import { ArcBadge } from "./components/ui/arc/badge";
import { ArcButton } from "./components/ui/arc/button";
import { Card, CardContent, CardHeader, CardTitle } from "./components/ui/card";
import { Input } from "./components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "./components/ui/table";

// The default artifact shape: answer first, controls beside consequences,
// one primary action, no helper text explaining the interface. Replace the
// rows with bound data (agenticos.onData) or supplied values; never fetch.
const ROWS = [
  { name: "North", value: 128, status: "On track" },
  { name: "South", value: 96, status: "Watch" },
  { name: "West", value: 61, status: "At risk" },
] as const;

export default function App() {
  const [query, setQuery] = useState("");
  const [onlyAtRisk, setOnlyAtRisk] = useState(false);
  const rows = useMemo(
    () => ROWS.filter(
      (row) =>
        row.name.toLowerCase().includes(query.toLowerCase()) &&
        (!onlyAtRisk || row.status === "At risk"),
    ),
    [query, onlyAtRisk],
  );
  const total = rows.reduce((sum, row) => sum + row.value, 0);
  return (
    <main className="mx-auto flex max-w-4xl flex-col gap-4 p-4 sm:p-6">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Untitled app</h1>
          <p className="text-sm text-muted-foreground">The answer in one sentence.</p>
        </div>
        <ArcBadge tone={onlyAtRisk ? "danger" : "neutral"} dot>
          {rows.length} of {ROWS.length}
        </ArcBadge>
      </header>
      <section className="flex flex-wrap items-center gap-2">
        <Input
          aria-label="Filter"
          placeholder="Filter"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          className="max-w-56"
        />
        <ArcButton variant="secondary" onClick={() => setOnlyAtRisk((value) => !value)}>
          {onlyAtRisk ? "Show all" : "At risk only"}
        </ArcButton>
      </section>
      <Card>
        <CardHeader>
          <CardTitle>Total {total}</CardTitle>
        </CardHeader>
        <CardContent>
          {rows.length === 0 ? (
            <p className="text-sm text-muted-foreground">Nothing matches.</p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Name</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead className="text-right">Value</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {rows.map((row) => (
                  <TableRow key={row.name}>
                    <TableCell className="font-medium">{row.name}</TableCell>
                    <TableCell>
                      <ArcBadge
                        tone={row.status === "On track" ? "success" : row.status === "Watch" ? "warning" : "danger"}
                        dot
                      >
                        {row.status}
                      </ArcBadge>
                    </TableCell>
                    <TableCell className="text-right tabular-nums">{row.value}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </main>
  );
}
