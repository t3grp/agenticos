// Pattern: evidence report. Copy into src/App.tsx, keep the imports.
// Lead with the conclusion; sources and dates beside the claim; the table
// reconciles with the headline. No helper text, no decorative cards.
import { ArcBadge } from "./components/ui/arc/badge";
import { Card, CardContent, CardHeader, CardTitle } from "./components/ui/card";

export default function Report() {
  return (
    <main className="mx-auto flex max-w-3xl flex-col gap-4 p-4 sm:p-6">
      <header>
        <ArcBadge tone="info">12 Dec 2026</ArcBadge>
        <h1 className="mt-2 text-2xl font-semibold tracking-tight">The conclusion, first</h1>
        <p className="mt-1 text-sm text-muted-foreground">Why it holds, in one sentence, with its source.</p>
      </header>
      <Card>
        <CardHeader><CardTitle>Evidence</CardTitle></CardHeader>
        <CardContent className="text-sm">The numbers the conclusion rests on, units included.</CardContent>
      </Card>
      <Card>
        <CardHeader><CardTitle>Caveats</CardTitle></CardHeader>
        <CardContent className="text-sm">What would change the answer.</CardContent>
      </Card>
    </main>
  );
}
