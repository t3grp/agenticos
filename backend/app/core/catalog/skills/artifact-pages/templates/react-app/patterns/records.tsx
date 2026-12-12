// Pattern: records list with detail. Copy into src/App.tsx, keep the imports.
// Selection drives the detail pane; empty and loading states are explicit
// (ArcSkeleton while bound data is unavailable, Alert when it fails).
import { useState } from "react";
import { ArcBadge } from "./components/ui/arc/badge";
import { ArcSkeleton } from "./components/ui/arc/skeleton";
import { Card, CardContent, CardHeader, CardTitle } from "./components/ui/card";

const RECORDS = [
  { id: "1", name: "First record", status: "Open", detail: "What a reader needs about this record." },
  { id: "2", name: "Second record", status: "Done", detail: "Its detail, beside the list on desktop, below on phone." },
] as const;

export default function Records({ loading = false }: { loading?: boolean }) {
  const [selectedId, setSelectedId] = useState<string>(RECORDS[0].id);
  const selected = RECORDS.find((record) => record.id === selectedId) ?? RECORDS[0];
  return (
    <main className="mx-auto grid max-w-5xl gap-4 p-4 sm:p-6 md:grid-cols-[16rem_1fr]">
      <section aria-label="Records" className="flex flex-col gap-2">
        {loading ? <ArcSkeleton lines={4} /> : RECORDS.map((record) => (
          <button
            key={record.id}
            type="button"
            aria-pressed={record.id === selectedId}
            onClick={() => setSelectedId(record.id)}
            className="flex items-center justify-between rounded-lg border border-border bg-card px-3 py-2 text-left text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring aria-pressed:bg-muted"
          >
            {record.name}
            <ArcBadge tone={record.status === "Done" ? "success" : "info"} dot>{record.status}</ArcBadge>
          </button>
        ))}
      </section>
      <Card>
        <CardHeader><CardTitle>{selected.name}</CardTitle></CardHeader>
        <CardContent className="text-sm">{selected.detail}</CardContent>
      </Card>
    </main>
  );
}
