"use client";

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { NextIntlClientProvider } from "next-intl";
import { beforeEach, describe, expect, it, vi } from "vitest";

import messages from "../../../messages/en.json";
import { TodayPage } from "./today-page";

const state = vi.hoisted(() => ({
  ask: vi.fn(),
  push: vi.fn(),
  mutate: vi.fn(),
  permissions: { isLoaded: true, can: () => true } as {
    isLoaded: boolean;
    can: (perm: string) => boolean;
  },
  pending: { count: 0, isLoading: false, error: null as Error | null },
  suggested: { suggestions: [] as unknown[], isLoading: false, error: null as Error | null },
  questions: { count: 0, isLoading: false, error: null as Error | null },
  workflowQuestions: { count: 0, isLoading: false, error: null as Error | null },
  threads: { threads: [] as unknown[], isLoading: false, error: null as Error | null },
  runs: { runs: [] as unknown[], isLoading: false, error: null as Error | null },
  boards: {
    data: [] as unknown[] | undefined,
    isLoading: false,
    error: null as Error | null,
  },
  taskReads: [] as { data?: { items: unknown[] }; isLoading: boolean; error: Error | null }[],
  userId: "u1" as string | undefined,
  tenant: "org1" as string | null,
  queries: [] as { queryFn: (arg: { signal: AbortSignal }) => Promise<unknown> }[],
  listTasks: vi.fn(async () => ({ items: [], has_more: false })),
}));

vi.mock("@/lib/locale-navigation", () => ({ useRouter: () => ({ push: state.push }) }));
vi.mock("@tanstack/react-query", () => ({
  useQueries: ({ queries }: { queries: typeof state.queries }) => {
    state.queries = queries;
    return state.taskReads.slice(0, queries.length);
  },
}));
vi.mock("@/hooks/use-pending-approvals", () => ({ usePendingApprovals: () => state.pending }));
vi.mock("@/hooks/use-suggestions", () => ({ useSuggestions: () => state.suggested }));
vi.mock("@/hooks/use-waiting-chat-questions", () => ({
  useWaitingChatQuestions: () => state.questions,
}));
vi.mock("@/hooks/use-waiting-workflow-questions", () => ({
  useWaitingWorkflowQuestions: () => state.workflowQuestions,
}));
vi.mock("@/hooks/use-agent-messages", () => ({
  useAgentMessageThreads: () => state.threads,
}));
vi.mock("@/hooks/use-runs", () => ({ useRuns: () => state.runs }));
vi.mock("@/hooks/use-durable-tasks", () => ({
  useDurableTasks: () => ({
    boards: state.boards,
    update: { mutate: state.mutate, isPending: false },
  }),
}));
vi.mock("@/lib/tasks-api", () => ({
  listDurableTasks: (...args: unknown[]) => state.listTasks(...(args as [])),
}));
vi.mock("@/hooks/use-permissions", () => ({ usePermissions: () => state.permissions }));
vi.mock("@/hooks/use-organizations", () => ({ useTenantId: () => state.tenant }));
vi.mock("@/stores/agenticos-ask-store", () => ({
  useAgenticOSAskStore: (select: (s: { ask: typeof state.ask }) => unknown) =>
    select({ ask: state.ask }),
}));
vi.mock("@/stores/auth-store", () => ({
  useAuthStore: (select: (s: { user?: { id: string } }) => unknown) =>
    select({ user: state.userId ? { id: state.userId } : undefined }),
}));

function task(over: Record<string, unknown> = {}) {
  return {
    id: "t1",
    table_id: "board1",
    title: "Ship the report",
    description: "Q4 numbers",
    status: "waiting_for_user",
    next_actor: "user",
    due_at: null,
    assignee_user_id: null,
    ...over,
  };
}

function renderPage() {
  return render(
    <NextIntlClientProvider locale="en" messages={messages}>
      <TodayPage />
    </NextIntlClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  state.permissions = { isLoaded: true, can: () => true };
  state.pending = { count: 0, isLoading: false, error: null };
  state.suggested = { suggestions: [], isLoading: false, error: null };
  state.questions = { count: 0, isLoading: false, error: null };
  state.workflowQuestions = { count: 0, isLoading: false, error: null };
  state.threads = { threads: [], isLoading: false, error: null };
  state.runs = { runs: [], isLoading: false, error: null };
  state.boards = { data: [], isLoading: false, error: null };
  state.taskReads = [];
  state.userId = "u1";
  state.tenant = "org1";
});

describe("TodayPage", () => {
  it("shows loading, then the all-clear empty state", () => {
    state.pending.isLoading = true;
    const { rerender } = renderPage();
    expect(screen.queryByText("All clear")).not.toBeInTheDocument();

    state.pending.isLoading = false;
    rerender(
      <NextIntlClientProvider locale="en" messages={messages}>
        <TodayPage />
      </NextIntlClientProvider>,
    );
    expect(screen.getByText("All clear")).toBeInTheDocument();
  });

  it("shows the error state when every source fails empty, and retries", async () => {
    const reload = vi.fn();
    Object.defineProperty(window, "location", {
      value: { ...window.location, reload },
      configurable: true,
    });
    state.pending.error = new Error("down");
    state.boards.data = undefined;
    renderPage();
    expect(screen.getByText("Today could not be loaded.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(reload).toHaveBeenCalled();
  });

  it("builds the full feed, reviews, completes and discusses items", async () => {
    const user = userEvent.setup();
    state.pending.count = 2;
    state.questions.count = 1;
    state.workflowQuestions.count = 1;
    state.suggested.suggestions = [{ id: "s1" }];
    state.boards.data = [
      { table_id: "board1", can_edit: true },
      { table_id: "board2", can_edit: false },
    ];
    const overdue = task({
      id: "t-overdue",
      title: "Overdue task",
      due_at: new Date(Date.now() - 60_000).toISOString(),
      assignee_user_id: "u1",
    });
    const waiting = task({ id: "t-waiting", title: "Waiting task", table_id: "board2" });
    const other = task({ id: "t-other", title: "Someone else's", assignee_user_id: "u2" });
    state.taskReads = [
      { data: { items: [overdue, other] }, isLoading: false, error: null },
      { data: { items: [waiting] }, isLoading: false, error: new Error("partial") },
    ];
    state.runs.runs = [
      {
        id: "r1",
        status: "failed",
        started_at: new Date().toISOString(),
        preview: "Nightly sync",
        error: "boom",
      },
      {
        id: "r2",
        status: "timed_out",
        started_at: new Date().toISOString(),
        preview: null,
        error: null,
      },
    ];
    state.threads.threads = [
      {
        id: "m1",
        unread: true,
        agent_a: { name: "Scout" },
        agent_b: { name: "Writer" },
        last_message: { body: "Draft ready" },
      },
      {
        id: "m2",
        unread: true,
        agent_a: { name: "Scout" },
        agent_b: { name: "Ops" },
        last_message: null,
      },
      {
        id: "m3",
        unread: false,
        agent_a: { name: "Scout" },
        agent_b: { name: "Ops" },
        last_message: null,
      },
    ];
    renderPage();

    expect(screen.getAllByText("2 decisions are waiting").length).toBeGreaterThan(0);
    expect(screen.getAllByText("2 questions are waiting").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Overdue task").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Overdue").length).toBeGreaterThan(0);
    expect(screen.queryByText("Someone else's")).not.toBeInTheDocument();
    expect(screen.getAllByText("Nightly sync").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Run failed").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Scout ↔ Writer").length).toBeGreaterThan(0);
    expect(screen.getAllByText("1 suggestion is waiting").length).toBeGreaterThan(0);

    // Discuss the default selection with a typed note attached.
    await user.type(screen.getByLabelText("Ask about this item…"), "Start with the refund");
    await user.click(screen.getByRole("button", { name: "Discuss" }));
    expect(state.ask).toHaveBeenCalledWith(expect.stringContaining("Start with the refund"));
    expect(state.push).toHaveBeenCalledWith("/chat");

    // Select the overdue task and complete it in one click.
    await user.click(screen.getByRole("button", { name: /Overdue task/ }));
    await user.click(screen.getByRole("button", { name: "Complete" }));
    expect(state.mutate).toHaveBeenCalledWith({ task: overdue, status: "done" });
    expect(screen.getByRole("link", { name: "Open" })).toHaveAttribute("href", "/work");

    // A task on a read-only board offers no Complete, and discuss sends bare context.
    await user.click(screen.getByRole("button", { name: /Waiting task/ }));
    expect(screen.queryByRole("button", { name: "Complete" })).not.toBeInTheDocument();
    expect(screen.getAllByText("Q4 numbers").length).toBeGreaterThan(0);
    await user.clear(screen.getByLabelText("Ask about this item…"));
    await user.click(screen.getByRole("button", { name: "Discuss" }));
    expect(state.ask).toHaveBeenLastCalledWith(expect.stringContaining("Waiting task"));

    // The board read itself goes through the tasks API.
    const signal = new AbortController().signal;
    await state.queries[0]!.queryFn({ signal });
    expect(state.listTasks).toHaveBeenCalledWith("board1", 0, signal);

    // Failure and thread selections carry their own context.
    await user.click(screen.getByRole("button", { name: /Nightly sync/ }));
    expect(screen.getAllByText("boom").length).toBeGreaterThan(0);
    await user.click(screen.getByRole("button", { name: /Scout ↔ Writer/ }));
    expect(screen.getAllByText("Draft ready").length).toBeGreaterThan(0);
  });

  it("hides sources the caller cannot view", () => {
    state.permissions = { isLoaded: true, can: () => false };
    state.boards.data = [{ table_id: "board1", can_edit: true }];
    state.taskReads = [{ data: { items: [task()] }, isLoading: false, error: null }];
    state.runs.runs = [
      { id: "r1", status: "failed", started_at: new Date().toISOString(), preview: "Nope" },
    ];
    state.threads.threads = [
      {
        id: "m1",
        unread: true,
        agent_a: { name: "A" },
        agent_b: { name: "B" },
        last_message: null,
      },
    ];
    state.userId = undefined;
    state.tenant = null;
    renderPage();
    expect(screen.getByText("All clear")).toBeInTheDocument();
  });

  it("waits for permissions before deciding what is empty", () => {
    state.permissions = { isLoaded: false, can: () => true };
    state.threads.isLoading = true;
    renderPage();
    expect(screen.getByText("All clear")).toBeInTheDocument();
  });
});
