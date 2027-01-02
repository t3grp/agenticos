import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { NextIntlClientProvider } from "next-intl";
import { beforeEach, expect, it, vi } from "vitest";

import messages from "../../../messages/en.json";
import type { Overview, OverviewItem } from "@/lib/overview-api";
import { useUnsavedChangesStore } from "@/stores/unsaved-changes-store";

import { CaptainPage } from "./captain-page";

const api = vi.hoisted(() => ({
  readOverview: vi.fn(),
  openOverview: vi.fn(),
  chooseOverviewAgent: vi.fn(),
  moveOverviewChat: vi.fn(),
}));
const org = vi.hoisted(() => ({ captain: true }));
const needs = vi.hoisted(() => ({
  approvals: 0,
  questions: [] as { run_id: string; conversation_id: string; conversation_title: string }[],
}));

vi.mock("@/lib/overview-api", async (original) => ({ ...(await original()), ...api }));
vi.mock("@/hooks/use-organizations", () => ({
  useTenantId: () => "org-1",
  useCaptainEnabled: () => org.captain,
  useOrganizationList: () => ({ data: [{ id: "org-1" }], isLoading: false }),
}));
vi.mock("@/hooks/use-permissions", () => ({
  usePermissions: () => ({ can: () => true, isLoaded: true, isLoading: false }),
}));
vi.mock("@/hooks/use-agents", () => ({
  useAgents: () => ({
    agents: [{ id: "a1", name: "Chief of Staff", status: "published", can_run: true }],
    isLoading: false,
    error: null,
  }),
}));
vi.mock("@/stores/auth-store", () => ({
  useAuthStore: (pick: (state: unknown) => unknown) => pick({ user: { id: "u1" } }),
}));
vi.mock("@/stores/org-store", () => ({
  useOrgStore: (pick: (state: unknown) => unknown) => pick({ activeOrgId: "org-1" }),
}));
vi.mock("@/components/overview/overview-chat", () => ({
  OverviewChat: ({ conversationId, agentId }: { conversationId: string; agentId?: string }) => (
    <div data-testid={agentId ? "captain-chat" : "opened-thread"}>{conversationId}</div>
  ),
}));
vi.mock("@/hooks/use-pending-approvals", () => ({
  usePendingApprovals: () => ({
    count: needs.approvals,
    tools: [],
    steps: [],
    decidesAll: true,
  }),
}));
vi.mock("@/hooks/use-waiting-chat-questions", () => ({
  useWaitingChatQuestions: () => ({ count: needs.questions.length, items: needs.questions }),
}));
vi.mock("@/hooks/use-waiting-workflow-questions", () => ({
  useWaitingWorkflowQuestions: () => ({ count: 0, items: [] }),
}));
vi.mock("@/components/inbox/approvals-waiting", () => ({
  ApprovalsWaiting: () => <div data-testid="approvals-waiting" />,
}));

function item(id: string, title: string, over: Partial<OverviewItem> = {}): OverviewItem {
  return {
    conversation_id: id,
    title,
    status: "open",
    waiting_for: null,
    is_task: false,
    group_id: null,
    agents: [],
    active_at: "2026-12-20T10:00:00Z",
    ...over,
  };
}

const PAGE: Overview = {
  captain_enabled: true,
  agent_id: "a1",
  conversation_id: "home",
  sorting: "on",
  groups: [{ id: "g1", name: "Month end", reason: "It closes the books." }],
  items: [
    item("pay", "Pay suppliers", { status: "needs_you", waiting_for: "approval", group_id: "g1" }),
    item("shelf", "Shelving", { status: "working" }),
    item("done", "Filed taxes", { status: "done" }),
  ],
};

function show() {
  api.openOverview.mockResolvedValue(PAGE);
  api.readOverview.mockResolvedValue(PAGE);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <NextIntlClientProvider locale="en" messages={messages}>
      <QueryClientProvider client={client}>
        <CaptainPage />
      </QueryClientProvider>
    </NextIntlClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  org.captain = true;
  needs.approvals = 0;
  needs.questions = [];
  window.history.replaceState(null, "", "/captain");
  useUnsavedChangesStore.setState({ sources: {}, prompt: null });
  api.moveOverviewChat.mockResolvedValue(undefined);
});

it("shows the Captain chat beside the crew tree in Needs you, Working, Done order", async () => {
  show();
  expect(await screen.findByTestId("captain-chat")).toHaveTextContent("home");
  const headings = screen
    .getAllByRole("heading", { level: 3 })
    .map((heading) => heading.textContent);
  expect(headings).toEqual(["Needs you", "Working", "Done"]);
  expect(screen.getByText("1 needs you")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /Pay suppliers/ })).toBeInTheDocument();
});

it("opens a crew thread beside the Captain, and back returns to the tree", async () => {
  const user = userEvent.setup();
  show();
  await user.click(await screen.findByRole("button", { name: /Shelving/ }));
  expect(await screen.findByTestId("opened-thread")).toHaveTextContent("shelf");
  expect(screen.getByTestId("captain-chat")).toHaveTextContent("home");
  await user.click(screen.getByRole("button", { name: /All tasks/ }));
  expect(await screen.findByRole("button", { name: /Shelving/ })).toBeInTheDocument();
});

it("aggregates approvals and questions into the needs-you card", async () => {
  const user = userEvent.setup();
  needs.approvals = 2;
  needs.questions = [{ run_id: "r1", conversation_id: "pay", conversation_title: "Pay suppliers" }];
  show();
  expect(await screen.findByText("Needs you · 3")).toBeInTheDocument();
  expect(screen.getByTestId("approvals-waiting")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Answer/ }));
  expect(await screen.findByTestId("opened-thread")).toHaveTextContent("pay");
});

it("stays off until the organization opts in", async () => {
  org.captain = false;
  show();
  expect(await screen.findByText("Captain is off for this organization")).toBeInTheDocument();
  expect(api.openOverview).not.toHaveBeenCalled();
});
