import { useState } from "react";
import { Button } from "./components/ui/button";

// Replace this with the app. Components live in src/components/ui/ (shadcn
// patterns); layout and type are Tailwind utilities; data arrives through
// the artifact bindings bridge, never a fetch.
export default function App() {
  const [count, setCount] = useState(0);
  return (
    <main className="mx-auto flex max-w-3xl flex-col gap-4 p-6">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Untitled app</h1>
        <p className="text-sm text-muted-foreground">The answer in one sentence.</p>
      </header>
      <section className="rounded-lg border border-border bg-card p-4">
        <p className="text-sm">Count: {count}</p>
        <Button className="mt-3" onClick={() => setCount((n) => n + 1)}>
          Increment
        </Button>
      </section>
    </main>
  );
}
