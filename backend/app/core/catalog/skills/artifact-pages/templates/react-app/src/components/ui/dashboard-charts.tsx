// Copy into the artifact project. Null means unknown, never zero.
export type ValueRow = { label: string; value: number | null };
export type StackRow = { label: string; values: (number | null)[] };
const valid = (n: number | null): n is number => n !== null && Number.isFinite(n) && n >= 0;
const fills = ["fill-foreground", "fill-foreground/60", "fill-foreground/30"];
const swatches = ["bg-foreground", "bg-foreground/60", "bg-foreground/30"];

export function StackedBars({ rows, series, tableId }: { rows: StackRow[]; series: string[]; tableId: string }) {
  const complete = rows.filter((r) => r.values.length === series.length && r.values.every(valid));
  if (!rows.length || !series.length || series.length > fills.length) return <p className="text-sm text-muted-foreground">No data to chart.</p>;
  const max = Math.max(1, ...complete.map((r) => r.values.reduce<number>((a, b) => a + (b ?? 0), 0)));
  const width = 80 / rows.length;
  return <>
    <div className="text-xs text-muted-foreground">Scale: 0–{max} completed items</div>
    <svg viewBox="0 0 100 54" className="h-48 w-full" preserveAspectRatio="none" role="img" aria-label="Daily completed items by team" aria-describedby={tableId}>
      
      {rows.map((row, i) => { let bottom = 48; if (row.values.length !== series.length || !row.values.every(valid)) return null; return row.values.map((value, j) => { const height = (value ?? 0) / max * 42; bottom -= height; return <rect key={`${i}-${j}`} x={12 + i * width} y={bottom} width={width * 0.7} height={height} className={fills[j]} />; }); })}
    </svg>
    <div className="flex justify-around gap-1 text-xs text-muted-foreground">{rows.map((r, i) => <span key={i}>{r.label}</span>)}</div>
    <div className="flex flex-wrap gap-3 text-xs">{series.map((s, i) => <span key={s}><span aria-hidden="true" className={`mr-1 inline-block h-2 w-2 ${swatches[i]}`} />{s}</span>)}</div>
    <details id={tableId} className="mt-3 text-sm"><summary className="cursor-pointer font-medium">Daily values</summary><div className="overflow-x-auto"><table className="mt-2 w-full text-left"><caption className="sr-only">Completed items by day and team</caption><thead><tr><th scope="col">Day</th>{series.map((s) => <th scope="col" className="px-2 text-right" key={s}>{s}</th>)}</tr></thead><tbody>{rows.map((r, i) => <tr key={i}><th scope="row" className="font-normal">{r.label}</th>{series.map((_, j) => <td key={j} className="px-2 text-right tabular-nums">{valid(r.values[j] ?? null) ? r.values[j] : "—"}</td>)}</tr>)}</tbody></table></div></details>
  </>;
}

export function ValueChart({ rows, tableId, variant, unit }: { rows: ValueRow[]; tableId: string; variant: "bar" | "line"; unit: string }) {
  const data = rows;
  const known = data.flatMap((r) => valid(r.value) ? [r.value] : []);
  if (!data.length || !known.length) return <p className="text-sm text-muted-foreground">No data to chart.</p>;
  const max = Math.max(1, ...known);
  const x = (i: number) => data.length === 1 ? 50 : 8 + i * 84 / (data.length - 1);
  const y = (v: number) => 48 - v / max * 42;
  return <>
    {variant === "bar" ? <div className="space-y-2">{data.map((r, i) => <div key={i} className="grid grid-cols-[minmax(5rem,1fr)_3fr_auto] items-center gap-2 text-sm"><span className="break-words">{r.label}</span><div className="h-3 bg-muted" aria-hidden="true"><div className="h-full bg-foreground/70" style={{ width: valid(r.value) ? `${r.value / max * 100}%` : "0%" }} /></div><span className="tabular-nums">{valid(r.value) ? r.value : "—"}</span></div>)}<div className="flex justify-between text-xs text-muted-foreground"><span>0</span><span>{max} {unit}</span></div></div> : <><div className="text-xs text-muted-foreground">Scale: 0–{max} {unit}</div><svg viewBox="0 0 100 54" className="h-48 w-full" preserveAspectRatio="none" role="img" aria-label="Daily trend" aria-describedby={tableId}>
      
      {data.map((r, i) => { const prev = data[i - 1]; return i > 0 && valid(r.value) && prev && valid(prev.value) ? <line key={`l${i}`} x1={x(i - 1)} y1={y(prev.value)} x2={x(i)} y2={y(r.value)} className="stroke-foreground" strokeWidth="0.6" /> : null; })}
      {data.map((r, i) => <g key={i}>{valid(r.value) && <circle cx={x(i)} cy={y(r.value)} r="1" className="fill-foreground" />}</g>)}
    </svg><div className="flex justify-between gap-1 text-xs text-muted-foreground">{data.map((r, i) => <span key={i}>{r.label}</span>)}</div></>}
    <details id={tableId} className="mt-3 text-sm"><summary className="cursor-pointer font-medium">Exact values</summary><table className="mt-2 w-full text-left"><caption className="sr-only">Values in chart order</caption><thead><tr><th scope="col">Label</th><th scope="col" className="text-right">{unit}</th></tr></thead><tbody>{data.map((r, i) => <tr key={i}><th scope="row" className="font-normal">{r.label}</th><td className="text-right tabular-nums">{valid(r.value) ? r.value : "—"}</td></tr>)}</tbody></table></details>
  </>;
}
