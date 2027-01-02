import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiClient } from "@/lib/api-client";
import {
  bulkRoutineFleet,
  fetchRoutineFleet,
  fleetAttentionCount,
  fleetHealthVariant,
  type RoutineFleetSummary,
} from "./routine-fleet-api";

vi.mock("@/lib/api-client", () => ({
  apiClient: { get: vi.fn(), post: vi.fn() },
}));

const summary: RoutineFleetSummary = {
  total: 20,
  active: 8,
  paused: 3,
  auto_stopped: 1,
  setup_required: 2,
  budget_paused: 1,
  overdue: 1,
  failing: 2,
  never_run: 1,
  stale: 1,
  cost_window_usd: "12.50",
  runs_window: 40,
  failed_runs_window: 5,
  blocked_attempts_window: 2,
};

describe("routine fleet api", () => {
  beforeEach(() => vi.clearAllMocks());

  it("reads the fleet with defaults", async () => {
    vi.mocked(apiClient.get).mockResolvedValue({ items: [], total: 0 });
    await fetchRoutineFleet({});
    expect(apiClient.get).toHaveBeenCalledWith("/triggers/fleet?sort=attention&skip=0&limit=50");
  });

  it("passes search, health, sort and paging to the server", async () => {
    vi.mocked(apiClient.get).mockResolvedValue({ items: [], total: 0 });
    await fetchRoutineFleet({
      search: "  nightly sync ",
      health: "failing",
      sort: "cost",
      skip: 50,
      limit: 25,
    });
    expect(apiClient.get).toHaveBeenCalledWith(
      "/triggers/fleet?search=nightly+sync&health=failing&sort=cost&skip=50&limit=25",
    );
  });

  it("omits a blank search and a null health", async () => {
    vi.mocked(apiClient.get).mockResolvedValue({ items: [], total: 0 });
    await fetchRoutineFleet({ search: "   ", health: null, sort: "next_fire" });
    expect(apiClient.get).toHaveBeenCalledWith("/triggers/fleet?sort=next_fire&skip=0&limit=50");
  });

  it("posts a bulk pause with the named routines", async () => {
    vi.mocked(apiClient.post).mockResolvedValue({ action: "pause", items: [] });
    await bulkRoutineFleet("pause", ["a", "b"]);
    expect(apiClient.post).toHaveBeenCalledWith("/triggers/fleet/bulk", {
      action: "pause",
      trigger_ids: ["a", "b"],
    });
  });

  it("counts only incident states as needing attention", () => {
    expect(fleetAttentionCount(summary)).toBe(7);
  });

  it("maps each health to its chip register", () => {
    expect(fleetHealthVariant("failing")).toBe("destructive");
    expect(fleetHealthVariant("auto_stopped")).toBe("destructive");
    expect(fleetHealthVariant("setup_required")).toBe("warning");
    expect(fleetHealthVariant("budget_paused")).toBe("warning");
    expect(fleetHealthVariant("overdue")).toBe("warning");
    expect(fleetHealthVariant("never_run")).toBe("warning");
    expect(fleetHealthVariant("stale")).toBe("warning");
    expect(fleetHealthVariant("active")).toBe("success");
    expect(fleetHealthVariant("paused")).toBe("outline");
  });
});
