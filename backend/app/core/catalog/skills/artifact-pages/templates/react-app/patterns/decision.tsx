// Pattern: decision workbench. Copy into src/App.tsx, keep the imports.
// Criteria beside ranked options; the score shows its calculation; changing
// a weight re-ranks immediately and reversibly.
import { useMemo, useState } from "react";
import { ArcBadge } from "./components/ui/arc/badge";
import { Card, CardContent, CardHeader, CardTitle } from "./components/ui/card";

const OPTIONS = [
  { name: "Option A", cost: 3, speed: 5 },
  { name: "Option B", cost: 5, speed: 2 },
] as const;

export default function Decision() {
  const [costWeight, setCostWeight] = useState(1);
  const ranked = useMemo(
    () => [...OPTIONS]
      .map((option) => ({ ...option, score: option.speed + (6 - option.cost) * costWeight }))
      .sort((a, b) => b.score - a.score),
    [costWeight],
  );
  return (
    <main className="mx-auto flex max-w-4xl flex-col gap-4 p-4 sm:p-6">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Choose</h1>
        <p className="text-sm text-muted-foreground">{ranked[0].name} leads at this weighting.</p>
      </header>
      <label className="flex items-center gap-3 text-sm">
        Cost weight
        <input
          type="range" min={0} max={3} step={0.5} value={costWeight}
          onChange={(event) => setCostWeight(Number(event.target.value))}
          className="accent-current"
        />
        <span className="tabular-nums">{costWeight}</span>
      </label>
      <div className="grid gap-3 sm:grid-cols-2">
        {ranked.map((option, index) => (
          <Card key={option.name}>
            <CardHeader>
              <CardTitle className="flex items-center justify-between">
                {option.name}
                {index === 0 ? <ArcBadge tone="success" dot>Leads</ArcBadge> : null}
              </CardTitle>
            </CardHeader>
            <CardContent className="text-sm tabular-nums">
              Score {option.score} = speed {option.speed} + (6 - cost {option.cost}) x {costWeight}
            </CardContent>
          </Card>
        ))}
      </div>
    </main>
  );
}
