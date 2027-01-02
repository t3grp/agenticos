import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { bulkRoutineFleet, fetchRoutineFleet } from "@/lib/routine-fleet-api";
import { useRoutineFleet } from "./use-routine-fleet";

vi.mock("@/lib/routine-fleet-api", () => ({
  fetchRoutineFleet: vi.fn(),
  bulkRoutineFleet: vi.fn(),
}));

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

describe("useRoutineFleet", () => {
  beforeEach(() => vi.clearAllMocks());

  it("reads the fleet for the given query", async () => {
    vi.mocked(fetchRoutineFleet).mockResolvedValue({
      items: [],
      total: 0,
      summary: {
        total: 0,
        active: 0,
        paused: 0,
        auto_stopped: 0,
        setup_required: 0,
        budget_paused: 0,
        overdue: 0,
        failing: 0,
        never_run: 0,
        stale: 0,
        cost_window_usd: 0,
        runs_window: 0,
        failed_runs_window: 0,
        blocked_attempts_window: 0,
      },
      window_days: 30,
      stale_after_days: 14,
      generated_at: "2027-01-02T00:00:00Z",
    });
    const query = { health: "failing" as const, sort: "cost" as const, skip: 0, limit: 50 };
    const { result } = renderHook(() => useRoutineFleet(query), { wrapper });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(fetchRoutineFleet).toHaveBeenCalledWith(query);
    expect(result.current.data?.total).toBe(0);
  });

  it("bulk-pauses and invalidates the trigger queries", async () => {
    vi.mocked(fetchRoutineFleet).mockResolvedValue({
      items: [],
      total: 0,
      summary: {
        total: 0,
        active: 0,
        paused: 0,
        auto_stopped: 0,
        setup_required: 0,
        budget_paused: 0,
        overdue: 0,
        failing: 0,
        never_run: 0,
        stale: 0,
        cost_window_usd: 0,
        runs_window: 0,
        failed_runs_window: 0,
        blocked_attempts_window: 0,
      },
      window_days: 30,
      stale_after_days: 14,
      generated_at: "2027-01-02T00:00:00Z",
    });
    vi.mocked(bulkRoutineFleet).mockResolvedValue({
      action: "pause",
      items: [{ trigger_id: "a", outcome: "changed", reason: null, is_active: false }],
      changed: 1,
      unchanged: 0,
      refused: 0,
    });
    const { result } = renderHook(() => useRoutineFleet({}), { wrapper });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    await act(async () => {
      await result.current.bulk.mutateAsync({ action: "pause", triggerIds: ["a"] });
    });
    expect(bulkRoutineFleet).toHaveBeenCalledWith("pause", ["a"]);
    // Invalidation under the shared prefix refetches the fleet.
    await waitFor(() => expect(fetchRoutineFleet).toHaveBeenCalledTimes(2));
  });
});
