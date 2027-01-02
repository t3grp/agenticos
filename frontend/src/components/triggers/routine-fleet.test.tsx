import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  bulkRoutineFleet,
  fetchRoutineFleet,
  type RoutineFleetItem,
  type RoutineFleetList,
} from "@/lib/routine-fleet-api";
import { RoutineFleet } from "./routine-fleet";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/routine-fleet-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/routine-fleet-api")>()),
  fetchRoutineFleet: vi.fn(),
  bulkRoutineFleet: vi.fn(),
}));

function item(overrides: Partial<RoutineFleetItem>): RoutineFleetItem {
  return {
    trigger_id: "t1",
    agent_id: "a1",
    agent_name: "Lead",
    agent_slug: "lead",
    name: "PR review sweep",
    trigger_type: "schedule",
    schedule_kind: "interval",
    interval_seconds: 900,
    cron_expression: null,
    time_zone: "Asia/Singapore",
    event_source: null,
    is_active: true,
    can_manage: true,
    health: "failing",
    never_run: false,
    stale: false,
    overdue: false,
    failing: true,
    setup_required: false,
    paused_for_budget: false,
    created_by_user_id: "u1",
    last_fired_at: "2027-01-02T07:00:00Z",
    next_fire_at: "2027-01-02T07:15:00Z",
    ends_at: null,
    last_run_status: "failed",
    last_run_at: "2027-01-02T07:00:00Z",
    consecutive_failures: 2,
    max_failures: 3,
    auto_stopped_at: null,
    monthly_budget_usd: "50.00",
    spent_this_month: "18.42",
    cost_window_usd: "18.42",
    runs_window: 10,
    failed_runs_window: 5,
    blocked_attempts_window: 0,
    created_at: "2026-12-01T00:00:00Z",
    updated_at: null,
    ...overrides,
  };
}

function fleet(items: RoutineFleetItem[], total = items.length): RoutineFleetList {
  return {
    items,
    total,
    summary: {
      total: 8,
      active: 3,
      paused: 1,
      auto_stopped: 1,
      setup_required: 1,
      budget_paused: 0,
      overdue: 0,
      failing: 1,
      never_run: 1,
      stale: 1,
      cost_window_usd: "77.08",
      runs_window: 40,
      failed_runs_window: 5,
      blocked_attempts_window: 4,
    },
    window_days: 30,
    stale_after_days: 14,
    generated_at: "2027-01-02T07:05:00Z",
  };
}

const rows = [
  item({}),
  item({
    trigger_id: "t2",
    name: null,
    agent_name: "Sync",
    health: "active",
    failing: false,
    consecutive_failures: 0,
    max_failures: null,
    failed_runs_window: 0,
    last_run_status: "completed",
    monthly_budget_usd: null,
    cost_window_usd: "42.10",
  }),
  item({
    trigger_id: "t3",
    name: "GitHub issue intake",
    health: "setup_required",
    trigger_type: "event",
    event_source: "github",
    can_manage: false,
    consecutive_failures: 0,
    max_failures: null,
    failed_runs_window: 0,
    blocked_attempts_window: 4,
    last_run_status: null,
    last_run_at: null,
    last_fired_at: null,
    next_fire_at: null,
    monthly_budget_usd: null,
    cost_window_usd: "0",
  }),
];

function renderFleet() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return render(<RoutineFleet />, { wrapper });
}

describe("RoutineFleet", () => {
  beforeEach(() => vi.clearAllMocks());

  it("shows the summary strip and the table rows", async () => {
    vi.mocked(fetchRoutineFleet).mockResolvedValue(fleet(rows));
    renderFleet();
    expect(await screen.findByText("need attention")).toBeInTheDocument();
    expect(screen.getByText("routines")).toBeInTheDocument();
    expect(screen.getByText("$77.08")).toBeInTheDocument();
    expect(screen.getByText("cost · 30d")).toBeInTheDocument();
    const table = screen.getByRole("table");
    expect(within(table).getByText("PR review sweep")).toBeInTheDocument();
    // An unnamed routine lists by its agent's name, above the agent line.
    expect(within(table).getAllByText("Sync")).toHaveLength(2);
    expect(within(table).getByText("failing")).toBeInTheDocument();
    expect(within(table).getByText("setup required")).toBeInTheDocument();
    expect(within(table).getByText(/2 consec \(limit 3\) · 5 failed\/30d/)).toBeInTheDocument();
    expect(within(table).getByText(/4 blocked\/30d/)).toBeInTheDocument();
    expect(within(table).getByText(/\$18\.42 of \$50\.00 this month/)).toBeInTheDocument();
    expect(within(table).getByText("never")).toBeInTheDocument();
    // The unmanageable row cannot be selected.
    expect(
      within(table).getByRole("checkbox", { name: "Select GitHub issue intake" }),
    ).toBeDisabled();
    expect(fetchRoutineFleet).toHaveBeenCalledWith(
      expect.objectContaining({ sort: "attention", skip: 0, limit: 50 }),
    );
  });

  it("searches, filters by state and sorts through the server", async () => {
    vi.mocked(fetchRoutineFleet).mockResolvedValue(fleet(rows));
    const user = userEvent.setup();
    renderFleet();
    await screen.findByText("need attention");
    await user.type(screen.getByPlaceholderText("Search routine or agent"), "sync");
    await waitFor(() =>
      expect(fetchRoutineFleet).toHaveBeenCalledWith(expect.objectContaining({ search: "sync" })),
    );
    await user.click(screen.getByRole("combobox", { name: "State" }));
    await user.click(await screen.findByRole("option", { name: "failing" }));
    await waitFor(() =>
      expect(fetchRoutineFleet).toHaveBeenCalledWith(
        expect.objectContaining({ health: "failing" }),
      ),
    );
    await user.click(screen.getByRole("combobox", { name: "State" }));
    await user.click(await screen.findByRole("option", { name: "All states" }));
    await waitFor(() =>
      expect(fetchRoutineFleet).toHaveBeenCalledWith(expect.objectContaining({ health: null })),
    );
    await user.click(screen.getByRole("combobox", { name: "Sort" }));
    await user.click(await screen.findByRole("option", { name: "Sort: cost 30d" }));
    await waitFor(() =>
      expect(fetchRoutineFleet).toHaveBeenCalledWith(expect.objectContaining({ sort: "cost" })),
    );
  });

  it("bulk-pauses the selection and reports changed, unchanged and refused", async () => {
    vi.mocked(fetchRoutineFleet).mockResolvedValue(fleet(rows));
    vi.mocked(bulkRoutineFleet).mockResolvedValue({
      action: "pause",
      items: [
        { trigger_id: "t1", outcome: "changed", reason: null, is_active: false },
        { trigger_id: "t2", outcome: "refused", reason: "not_manageable", is_active: true },
      ],
      changed: 1,
      unchanged: 0,
      refused: 1,
    });
    const user = userEvent.setup();
    renderFleet();
    const table = await screen.findByRole("table");
    await user.click(within(table).getByRole("checkbox", { name: "Select PR review sweep" }));
    await user.click(within(table).getByRole("checkbox", { name: "Select Sync" }));
    expect(screen.getByText("2 selected")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Pause selected" }));
    expect(bulkRoutineFleet).toHaveBeenCalledWith("pause", ["t1", "t2"]);
    expect(await screen.findByText(/1 changed · 0 unchanged · 1 refused/)).toBeInTheDocument();
    expect(screen.getByText(/Sync: not manageable/)).toBeInTheDocument();
    // The refused routine stays selected; the changed one leaves the selection.
    expect(screen.getByText("1 selected")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.queryByText("1 selected")).not.toBeInTheDocument();
  });

  it("selects the whole page and bulk-resumes", async () => {
    vi.mocked(fetchRoutineFleet).mockResolvedValue(fleet(rows));
    vi.mocked(bulkRoutineFleet).mockResolvedValue({
      action: "resume",
      items: [
        { trigger_id: "t1", outcome: "unchanged", reason: null, is_active: true },
        { trigger_id: "t2", outcome: "changed", reason: null, is_active: true },
      ],
      changed: 1,
      unchanged: 1,
      refused: 0,
    });
    const user = userEvent.setup();
    renderFleet();
    const table = await screen.findByRole("table");
    await user.click(
      within(table).getByRole("checkbox", { name: "Select all routines on this page" }),
    );
    expect(screen.getByText("2 selected")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Resume selected" }));
    expect(bulkRoutineFleet).toHaveBeenCalledWith("resume", ["t1", "t2"]);
    expect(await screen.findByText(/1 changed · 1 unchanged · 0 refused/)).toBeInTheDocument();
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument();
  });

  it("toasts a bulk failure and keeps the selection", async () => {
    vi.mocked(fetchRoutineFleet).mockResolvedValue(fleet(rows));
    vi.mocked(bulkRoutineFleet).mockRejectedValue(new Error("boom"));
    const user = userEvent.setup();
    renderFleet();
    const table = await screen.findByRole("table");
    await user.click(within(table).getByRole("checkbox", { name: "Select PR review sweep" }));
    await user.click(screen.getByRole("button", { name: "Pause selected" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(screen.getByText("1 selected")).toBeInTheDocument();
  });

  it("shows the empty state, and the no-matches state with a way back", async () => {
    vi.mocked(fetchRoutineFleet).mockResolvedValue(fleet([]));
    const user = userEvent.setup();
    renderFleet();
    expect(await screen.findByText("No routines yet")).toBeInTheDocument();
    await user.type(screen.getByPlaceholderText("Search routine or agent"), "zzz");
    expect(await screen.findByText("No routine matches that.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(await screen.findByText("No routines yet")).toBeInTheDocument();
    expect(screen.getByPlaceholderText("Search routine or agent")).toHaveValue("");
  });

  it("deselects one routine and the whole page", async () => {
    vi.mocked(fetchRoutineFleet).mockResolvedValue(fleet(rows));
    const user = userEvent.setup();
    renderFleet();
    const table = await screen.findByRole("table");
    const one = within(table).getByRole("checkbox", { name: "Select PR review sweep" });
    await user.click(one);
    expect(screen.getByText("1 selected")).toBeInTheDocument();
    await user.click(one);
    expect(screen.queryByText("1 selected")).not.toBeInTheDocument();
    const all = within(table).getByRole("checkbox", {
      name: "Select all routines on this page",
    });
    await user.click(all);
    expect(screen.getByText("2 selected")).toBeInTheDocument();
    await user.click(all);
    expect(screen.queryByText("2 selected")).not.toBeInTheDocument();
  });

  it("shows an error with retry instead of an empty fleet", async () => {
    vi.mocked(fetchRoutineFleet)
      .mockRejectedValueOnce(new Error("down"))
      .mockResolvedValue(fleet(rows));
    const user = userEvent.setup();
    renderFleet();
    expect(await screen.findByText("The fleet could not be read.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("need attention")).toBeInTheDocument();
  });

  it("renders odd rows: unknown status, no limit, fired without a run", async () => {
    vi.mocked(fetchRoutineFleet).mockResolvedValue(
      fleet([
        item({
          trigger_id: "t9",
          name: "Odd one",
          last_run_status: "mystery",
          max_failures: null,
          consecutive_failures: 1,
          failed_runs_window: 1,
        }),
        item({
          trigger_id: "t10",
          name: "Fired only",
          last_run_status: null,
          last_run_at: null,
          consecutive_failures: 0,
          max_failures: null,
          failed_runs_window: 0,
          monthly_budget_usd: null,
        }),
      ]),
    );
    vi.mocked(bulkRoutineFleet).mockResolvedValue({
      action: "pause",
      items: [
        { trigger_id: "t9", outcome: "refused", reason: "surprise", is_active: true },
        { trigger_id: "gone", outcome: "refused", reason: null, is_active: null },
      ],
      changed: 0,
      unchanged: 0,
      refused: 2,
    });
    const user = userEvent.setup();
    renderFleet();
    const table = await screen.findByRole("table");
    expect(within(table).getByText(/mystery ·/)).toBeInTheDocument();
    expect(within(table).getByText(/1 consec · 1 failed\/30d/)).toBeInTheDocument();
    expect(within(table).getByText("0")).toBeInTheDocument();
    await user.click(within(table).getByRole("checkbox", { name: "Select Odd one" }));
    await user.click(screen.getByRole("button", { name: "Pause selected" }));
    expect(await screen.findByText(/Odd one: refused/)).toBeInTheDocument();
    expect(screen.getByText(/gone: refused/)).toBeInTheDocument();
  });

  it("ticks its relative-time clock every minute", async () => {
    vi.mocked(fetchRoutineFleet).mockResolvedValue(fleet(rows));
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderFleet();
      await screen.findByText("need attention");
      await act(async () => {
        vi.advanceTimersByTime(60_000);
      });
    } finally {
      vi.useRealTimers();
    }
    expect(screen.getByText("need attention")).toBeInTheDocument();
  });

  it("caps selection at the bulk limit across pages, with the limit shown", async () => {
    const pageOf = (skip: number) =>
      Array.from({ length: 50 }, (_, index) =>
        item({
          trigger_id: `t${skip + index}`,
          name: `Routine ${skip + index}`,
          monthly_budget_usd: null,
        }),
      );
    vi.mocked(fetchRoutineFleet).mockImplementation(async (query) =>
      fleet(pageOf(query.skip ?? 0), 150),
    );
    const user = userEvent.setup();
    renderFleet();
    const table = await screen.findByRole("table");
    const selectAll = () =>
      within(table).getByRole("checkbox", { name: "Select all routines on this page" });
    await user.click(selectAll());
    expect(screen.getByText(/50 selected/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /next/i }));
    await within(table).findByText("Routine 50");
    // The first page's selection is now hidden, and says so.
    expect(screen.getByText(/50 not on this page/)).toBeInTheDocument();
    await user.click(selectAll());
    expect(screen.getByText(/100 selected/)).toBeInTheDocument();
    expect(screen.getByText(/limit 100 per bulk action/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /next/i }));
    await within(table).findByText("Routine 100");
    // At the cap, an unselected row cannot join the selection.
    expect(within(table).getByRole("checkbox", { name: "Select Routine 100" })).toBeDisabled();
    expect(screen.getByText(/100 not on this page/)).toBeInTheDocument();
    // Select-all at the cap adds nothing rather than overflowing it.
    await user.click(selectAll());
    expect(screen.getByText(/100 selected/)).toBeInTheDocument();
  });

  it("locks selection while a bulk action is in flight", async () => {
    vi.mocked(fetchRoutineFleet).mockResolvedValue(fleet(rows));
    let resolveBulk: (value: Awaited<ReturnType<typeof bulkRoutineFleet>>) => void = () => {};
    vi.mocked(bulkRoutineFleet).mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveBulk = resolve;
        }),
    );
    const user = userEvent.setup();
    renderFleet();
    const table = await screen.findByRole("table");
    await user.click(within(table).getByRole("checkbox", { name: "Select PR review sweep" }));
    await user.click(screen.getByRole("button", { name: "Pause selected" }));
    expect(within(table).getByRole("checkbox", { name: "Select Sync" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Clear" })).toBeDisabled();
    await act(async () => {
      resolveBulk({
        action: "pause",
        items: [{ trigger_id: "t1", outcome: "changed", reason: null, is_active: false }],
        changed: 1,
        unchanged: 0,
        refused: 0,
      });
    });
    expect(await screen.findByText(/1 changed · 0 unchanged · 0 refused/)).toBeInTheDocument();
  });

  it("pages through the server", async () => {
    vi.mocked(fetchRoutineFleet).mockResolvedValue(fleet(rows, 120));
    const user = userEvent.setup();
    renderFleet();
    await screen.findByText("need attention");
    await user.click(screen.getByRole("button", { name: /next/i }));
    await waitFor(() =>
      expect(fetchRoutineFleet).toHaveBeenCalledWith(expect.objectContaining({ skip: 50 })),
    );
  });
});
