import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { NextIntlClientProvider } from "next-intl";
import { beforeEach, expect, it, vi } from "vitest";

import messages from "../../../messages/en.json";
import { ApiError } from "@/lib/api-client";
import type { FollowUp, Overview, OverviewItem } from "@/lib/overview-api";

import { useUnsavedChangesStore } from "@/stores/unsaved-changes-store";

import { OPENED } from "./chat-guards";
import { OverviewPage } from "./overview-page";

const api = vi.hoisted(() => ({
  readOverview: vi.fn(),
  openOverview: vi.fn(),
  chooseOverviewAgent: vi.fn(),
  moveOverviewChat: vi.fn(),
  settleFollowUp: vi.fn(),
  snoozeFollowUp: vi.fn(),
}));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
const can = vi.hoisted(() => vi.fn(() => true));
const agents = vi.hoisted(() => ({ list: [] as unknown[], error: null as Error | null }));
const org = vi.hoisted(() => ({ id: "org-1" }));

vi.mock("@/lib/overview-api", async (original) => ({ ...(await original()), ...api }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/hooks/use-organizations", () => ({ useTenantId: () => org.id }));
vi.mock("@/hooks/use-permissions", () => ({
  usePermissions: () => ({ can, isLoaded: true, isLoading: false }),
}));
vi.mock("@/hooks/use-agents", () => ({
  useAgents: () => ({ agents: agents.list, isLoading: false, error: agents.error }),
}));
vi.mock("@/stores/auth-store", () => ({
  useAuthStore: (pick: (state: unknown) => unknown) => pick({ user: { id: "u1" } }),
}));
vi.mock("@/stores/org-store", () => ({
  useOrgStore: (pick: (state: unknown) => unknown) => pick({ activeOrgId: "org-1" }),
}));
// The conversation itself is the chat's to test; here it says which one it is and
// holds a link such as the agent writes.
vi.mock("./overview-chat", () => ({
  OverviewChat: ({ conversationId, agentId }: { conversationId: string; agentId?: string }) => (
    <div data-testid={agentId ? "ongoing" : "opened"}>
      {conversationId}
      {agentId &&
        Object.entries({ "Pay suppliers": "/chat?id=pay", Agents: "/agents" }).map(
          ([label, href]) => (
            <a key={href} href={href}>
              {label}
            </a>
          ),
        )}
    </div>
  ),
}));

function item(id: string, title: string | null, over: Partial<OverviewItem> = {}): OverviewItem {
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
  agent_id: "a1",
  conversation_id: "home",
  sorting: "on",
  follow_ups: [],
  groups: [
    { id: "g1", name: "Month end", reason: "It closes the books." },
    { id: "g2", name: "Store opening", reason: "Opening day." },
  ],
  items: [
    item("pay", "Pay suppliers", { status: "needs_you", waiting_for: "approval", group_id: "g1" }),
    item("shelf", "Shelving", { status: "working", group_id: "g2" }),
    item("loose", null),
  ],
};

function show(page: Overview = PAGE) {
  api.openOverview.mockResolvedValue(page);
  api.readOverview.mockResolvedValue(page);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <NextIntlClientProvider locale="en" messages={messages}>
      <QueryClientProvider client={client}>
        <OverviewPage />
      </QueryClientProvider>
    </NextIntlClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  can.mockReturnValue(true);
  org.id = "org-1";
  agents.error = null;
  window.history.replaceState(null, "", "/overview");
  useUnsavedChangesStore.setState({ sources: {}, prompt: null });
  api.moveOverviewChat.mockResolvedValue(undefined);
  api.settleFollowUp.mockResolvedValue(undefined);
  api.snoozeFollowUp.mockResolvedValue(undefined);
  agents.list = [
    { id: "a1", name: "Chief of Staff", status: "published", can_run: true },
    { id: "a2", name: "Finance Analyst", status: "published", can_run: true },
    { id: "a3", name: "Not mine", status: "published", can_run: false },
  ];
});

it("opens the page once and shows the ongoing chat beside the groups", async () => {
  show();
  expect(await screen.findByTestId("ongoing")).toHaveTextContent("home");
  expect(api.openOverview).toHaveBeenCalledTimes(1);
  const month = screen.getByRole("button", { name: /Month end/ });
  expect(month).toHaveTextContent("It closes the books.");
  expect(month).toHaveTextContent("1 needs you");
  expect(screen.getByText("Waiting for your approval")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /Not grouped/ })).toBeInTheDocument();
  expect(screen.getByText("Untitled chat")).toBeInTheDocument();
});

it("opens a chat beside the ongoing one, and goes back to the row it came from", async () => {
  const user = userEvent.setup();
  show();
  await user.click(await screen.findByRole("button", { name: /^Shelving/ }));
  expect(screen.getByTestId("opened")).toHaveTextContent("shelf");
  expect(screen.getByTestId("ongoing")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Shelving" })).toHaveFocus();
  expect(screen.getByRole("link", { name: "Open in Chat" })).toHaveAttribute(
    "href",
    "/chat?id=shelf",
  );

  await user.click(screen.getByRole("button", { name: "All tasks" }));
  expect(screen.queryByTestId("opened")).toBeNull();
  await waitFor(() => expect(screen.getByRole("button", { name: /^Shelving/ })).toHaveFocus());
});

it("opens what the agent links to beside the chat, and leaves other links alone", async () => {
  show();
  const link = await screen.findByRole("link", { name: "Pay suppliers" });
  expect(fireEvent.click(link, { metaKey: true })).toBe(true);
  expect(screen.queryByTestId("opened")).toBeNull();
  expect(fireEvent.click(screen.getByRole("link", { name: "Agents" }))).toBe(true);
  expect(fireEvent.click(link)).toBe(false);
  expect(screen.getByTestId("opened")).toHaveTextContent("pay");
});

it("moves a chat to another group, and puts it back when the server refuses", async () => {
  const user = userEvent.setup();
  show();
  await user.click(await screen.findByRole("button", { name: /^Pay suppliers/ }));
  const group = screen.getByRole("combobox", { name: "Group" });
  api.moveOverviewChat.mockRejectedValueOnce(new ApiError(404, "Group not found"));
  await user.selectOptions(group, "Store opening");
  expect(api.moveOverviewChat).toHaveBeenCalledWith("pay", "g2");
  await waitFor(() => expect(group).toHaveValue("g1"));

  await user.selectOptions(group, "Not grouped");
  expect(api.moveOverviewChat).toHaveBeenLastCalledWith("pay", null);
});

it("searches, narrows by status and regroups", async () => {
  const user = userEvent.setup();
  show();
  await screen.findByTestId("ongoing");
  await user.click(screen.getByRole("button", { name: "Working 1" }));
  expect(screen.queryByRole("button", { name: /^Pay suppliers/ })).toBeNull();
  expect(screen.getByRole("button", { name: /^Shelving/ })).toBeInTheDocument();
  await user.type(screen.getByPlaceholderText("Search tasks and chats"), "nothing");
  expect(screen.getByText("Nothing matches. Try another filter or search.")).toBeInTheDocument();
  await user.clear(screen.getByPlaceholderText("Search tasks and chats"));
  await user.click(screen.getByRole("button", { name: "All 3" }));

  await user.selectOptions(screen.getByRole("combobox", { name: "Group by" }), "By agent");
  const none = screen.getByRole("button", { name: /No agent yet/ });
  await user.click(none);
  expect(none).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("button", { name: /^Shelving/ })).toBeNull();
});

it("offers only the agents the person may run, and switches to one", async () => {
  const user = userEvent.setup();
  show();
  const picker = await screen.findByRole("combobox", { name: "Agent you talk to here" });
  expect(
    within(picker)
      .getAllByRole("option")
      .map((option) => option.textContent),
  ).toEqual(["Chief of Staff", "Finance Analyst"]);
  const switched = { ...PAGE, agent_id: "a2", conversation_id: "with-finance" };
  api.chooseOverviewAgent.mockResolvedValue(switched);
  api.readOverview.mockResolvedValue(switched);
  await user.selectOptions(picker, "Finance Analyst");
  expect(api.chooseOverviewAgent.mock.calls[0]?.[0]).toBe("a2");
  await waitFor(() => expect(screen.getByTestId("ongoing")).toHaveTextContent("with-finance"));
});

it("says why nothing is grouped, with the setting only for who may change it", async () => {
  const { unmount } = show({ ...PAGE, sorting: "off" });
  expect(await screen.findByRole("link", { name: "Open Proactivity settings" })).toHaveAttribute(
    "href",
    "/orgs/org-1/members?tab=proactivity",
  );
  unmount();
  can.mockReturnValue(false);
  const { unmount: again } = show({ ...PAGE, sorting: "off" });
  expect(await screen.findByText(/Proactivity is off for this organization/)).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Open Proactivity settings" })).toBeNull();
  again();
  can.mockReturnValue(true);
  show({ ...PAGE, sorting: "opted_out" });
  expect(await screen.findByText(/you turned proactive suggestions off/)).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Open Proactivity settings" })).toBeNull();
});

it("still lists the work where there is no agent to talk to", async () => {
  const none = { ...PAGE, agent_id: null, conversation_id: null };
  const { unmount } = show(none);
  expect(await screen.findByText("No agent to talk to yet")).toBeInTheDocument();
  expect(screen.getByRole("option", { name: "Choose an agent" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /^Shelving/ })).toBeInTheDocument();
  unmount();
  agents.list = [];
  show({ ...none, items: [] });
  expect(await screen.findByRole("link", { name: "Go to Agents" })).toHaveAttribute(
    "href",
    "/agents",
  );
  expect(
    screen.getByText("Your chats and tasks from the last 30 days will appear here."),
  ).toBeInTheDocument();
});

it("says the page could not be loaded, and tries again", async () => {
  const user = userEvent.setup();
  api.openOverview.mockRejectedValue(new Error("down"));
  api.readOverview.mockRejectedValueOnce(new Error("down"));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <NextIntlClientProvider locale="en" messages={messages}>
      <QueryClientProvider client={client}>
        <OverviewPage />
      </QueryClientProvider>
    </NextIntlClientProvider>,
  );
  expect(await screen.findByText("Overview could not be loaded.")).toBeInTheDocument();
  api.readOverview.mockResolvedValue(PAGE);
  await user.click(screen.getByRole("button", { name: /retry/i }));
  expect(await screen.findByTestId("ongoing")).toBeInTheDocument();
});

it("keeps the opened chat in the address, and leaves it when the browser goes back", async () => {
  const user = userEvent.setup();
  show();
  await user.click(await screen.findByRole("button", { name: /^Shelving/ }));
  expect(window.location.search).toBe("?chat=shelf");
  window.history.back();
  await waitFor(() => expect(screen.queryByTestId("opened")).toBeNull());
  expect(window.location.search).toBe("");
});

it("reads the list again for a chat that is not in it yet", async () => {
  show({ ...PAGE, items: [] });
  const link = await screen.findByRole("link", { name: "Pay suppliers" });
  api.readOverview.mockResolvedValue(PAGE);
  fireEvent.click(link);
  expect(screen.getByRole("heading", { name: "Chat" })).toBeInTheDocument();
  expect(await screen.findByRole("heading", { name: "Pay suppliers" })).toBeInTheDocument();
});

it("never shows the ongoing chat twice", async () => {
  const user = userEvent.setup();
  show({ ...PAGE, items: [item("home", "Chief of Staff"), ...PAGE.items] });
  await user.click(await screen.findByRole("button", { name: /^Chief of Staff/ }));
  expect(screen.queryByTestId("opened")).toBeNull();
  expect(screen.getByRole("tab", { name: "Chat" })).toHaveAttribute("data-state", "active");
});

it("asks before closing a chat with messages still queued", async () => {
  const user = userEvent.setup();
  show();
  await user.click(await screen.findByRole("button", { name: /^Shelving/ }));
  useUnsavedChangesStore.getState().register(OPENED, { discard: vi.fn() });
  await user.click(screen.getByRole("button", { name: "All tasks" }));
  expect(useUnsavedChangesStore.getState().prompt?.ids).toEqual([OPENED]);
  expect(screen.getByTestId("opened")).toBeInTheDocument();
});

it("keeps one organization's answer off another's page", async () => {
  let answer!: (page: Overview) => void;
  api.openOverview.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
  const other = { ...PAGE, conversation_id: "other-home", items: [], groups: [] };
  api.readOverview.mockResolvedValue(other);
  const page = (
    <NextIntlClientProvider locale="en" messages={messages}>
      <QueryClientProvider client={new QueryClient()}>
        <OverviewPage />
      </QueryClientProvider>
    </NextIntlClientProvider>
  );
  const view = render(page);
  api.openOverview.mockResolvedValue(other);
  org.id = "org-2";
  view.rerender(<div>{page}</div>);
  expect(await screen.findByTestId("ongoing")).toHaveTextContent("other-home");
  await act(async () => answer(PAGE));
  expect(screen.getByTestId("ongoing")).toHaveTextContent("other-home");
  expect(screen.queryByText("Shelving")).toBeNull();
});

it("says the ongoing chat could not be started, and tries again", async () => {
  const page = { ...PAGE, conversation_id: null };
  api.openOverview.mockRejectedValueOnce(new ApiError(503, "Busy"));
  show(page);
  expect(await screen.findByText("This chat could not be opened.")).toBeInTheDocument();
  api.openOverview.mockResolvedValue(PAGE);
  await userEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByTestId("ongoing")).toBeInTheDocument();
});

it("says the agents could not be loaded rather than that there are none", async () => {
  agents.list = [];
  agents.error = new Error("down");
  show({ ...PAGE, agent_id: null, conversation_id: null });
  expect(await screen.findByText("Your agents could not be loaded.")).toBeInTheDocument();
  expect(screen.queryByText("No agent to talk to yet")).toBeNull();
});

function followUp(id: string, title: string, over: Partial<FollowUp> = {}): FollowUp {
  return {
    id,
    title,
    offer: "",
    quote: `I'll ${title}`,
    conversation_id: "shelf",
    said_at: "2026-12-20T10:00:00Z",
    due_at: null,
    is_all_day: false,
    remind_at: null,
    ...over,
  };
}

const PROMISES: Overview = {
  ...PAGE,
  follow_ups: [
    followUp("f1", "Send the numbers", { due_at: "2020-01-03T12:00:00Z", is_all_day: true }),
    followUp("f2", "Book the room", { due_at: "2099-01-02T12:30:00Z" }),
    followUp("f3", "Call Priya"),
  ],
};

it("lists what the person said they would do, and opens where they said it", async () => {
  const user = userEvent.setup();
  show(PROMISES);
  const list = within(await screen.findByRole("region", { name: "Follow-ups" }));
  expect(list.getByText("Was due Fri, Jan 3")).toBeInTheDocument();
  expect(list.getByText(/^Due Fri, Jan 2, .*30/)).toBeInTheDocument();
  expect(list.getAllByRole("listitem")).toHaveLength(3);

  await user.type(screen.getByPlaceholderText("Search tasks and chats"), "shelving");
  expect(screen.queryByRole("region", { name: "Follow-ups" })).toBeNull();
  await user.clear(screen.getByPlaceholderText("Search tasks and chats"));

  await user.click(screen.getByRole("button", { name: /^Call Priya/ }));
  expect(screen.getByTestId("opened")).toHaveTextContent("shelf");
});

it("marks a follow-up done and takes it back", async () => {
  const user = userEvent.setup();
  show(PROMISES);
  await screen.findByRole("region", { name: "Follow-ups" });
  api.readOverview.mockResolvedValue({ ...PROMISES, follow_ups: PROMISES.follow_ups.slice(1) });
  await user.click(screen.getByRole("button", { name: "Mark “Send the numbers” done" }));
  expect(api.settleFollowUp).toHaveBeenCalledWith("f1", "done");
  await waitFor(() => expect(screen.queryByText("Send the numbers")).toBeNull());

  await waitFor(() => expect(toast.success).toHaveBeenCalled());
  const [said, options] = toast.success.mock.calls[0]!;
  expect(said).toBe("Marked as done.");
  api.readOverview.mockResolvedValue(PROMISES);
  act(() => options.action.onClick());
  expect(await screen.findByText("Send the numbers")).toBeInTheDocument();
  expect(api.settleFollowUp).toHaveBeenLastCalledWith("f1", "open");
  expect(toast.success).toHaveBeenCalledTimes(1);
});

it("puts a follow-up back when the server refuses to dismiss it", async () => {
  const user = userEvent.setup();
  show(PROMISES);
  api.settleFollowUp.mockRejectedValueOnce(new ApiError(404, "Follow-up not found"));
  await user.click(await screen.findByRole("button", { name: "Dismiss “Book the room”" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalled());
  expect(screen.getByText("Book the room")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Dismiss “Book the room”" }));
  await waitFor(() =>
    expect(toast.success.mock.calls[0]?.[0]).toBe("Dismissed. Your agent won't bring it up again."),
  );
});

it("snoozes a follow-up until the time picked", async () => {
  const user = userEvent.setup();
  show(PROMISES);
  await user.click(await screen.findByRole("button", { name: "Snooze “Call Priya”" }));
  await user.click(await screen.findByRole("menuitem", { name: "Tomorrow morning" }));
  expect(api.snoozeFollowUp).toHaveBeenCalledWith("f3", "tomorrow");
  await waitFor(() =>
    expect(toast.success).toHaveBeenCalledWith("Your agent will check in again tomorrow morning."),
  );
  expect(screen.getByText("Call Priya")).toBeInTheDocument();
});
