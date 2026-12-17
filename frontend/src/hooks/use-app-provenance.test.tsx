import { renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { AppProvenance } from "@/types/marketplace";

const state = vi.hoisted(() => ({ data: undefined as unknown }));

vi.mock("@tanstack/react-query", () => ({
  useQuery: () => ({ data: state.data }),
}));
vi.mock("@/lib/marketplace-api", () => ({
  marketplaceApi: { provenance: vi.fn() },
}));

// The suite-wide setup stubs this hook out (see vitest.setup.ts) so cards
// carrying the provenance badge render without a query client; this file is
// the one place that wants the real thing.
const { useAppProvenance } =
  await vi.importActual<typeof import("./use-app-provenance")>("./use-app-provenance");

const app: AppProvenance = {
  package_id: "group.t3.document-extraction",
  package_name: "Document Extraction",
  app_id: "app-1",
  app_title: "Document Extraction",
  resources: [
    { key: "app/main", kind: "app", id: "app-1", name: "Document Extraction" },
    { key: "workflow/extract", kind: "workflow", id: "wf-1", name: "Extract document" },
  ],
};

describe("useAppProvenance", () => {
  it("indexes every resource of an installed app by id", () => {
    state.data = [app];
    const { result } = renderHook(() => useAppProvenance());

    expect(result.current.apps).toEqual([app]);
    expect(result.current.byResourceId.get("wf-1")).toBe(app);
    expect(result.current.byResourceId.get("app-1")).toBe(app);
  });

  it("shows nothing before the answer arrives", () => {
    state.data = undefined;
    const { result } = renderHook(() => useAppProvenance());

    expect(result.current.apps).toEqual([]);
    expect(result.current.byResourceId.size).toBe(0);
  });

  it("shows nothing when the answer is not a list", () => {
    // Suites that stub the API client answer `{}` for every route; the badge
    // sits on cards those suites render, so that shape must not throw.
    state.data = {};
    const { result } = renderHook(() => useAppProvenance());

    expect(result.current.apps).toEqual([]);
    expect(result.current.byResourceId.size).toBe(0);
  });

  it("keeps an app whose resources are missing out of the index", () => {
    const bare = { ...app, resources: undefined } as unknown as AppProvenance;
    state.data = [bare];
    const { result } = renderHook(() => useAppProvenance());

    expect(result.current.apps).toEqual([bare]);
    expect(result.current.byResourceId.size).toBe(0);
  });
});
