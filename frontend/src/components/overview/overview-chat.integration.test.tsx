import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { NextIntlClientProvider } from "next-intl";
import { beforeEach, expect, it, vi } from "vitest";

import messages from "../../../messages/en.json";
import { useOrgStore } from "@/stores";
import { useAuthStore } from "@/stores/auth-store";
import { useComposerIntentStore } from "@/stores/composer-intent-store";

import { OverviewChat } from "./overview-chat";

// Two real chats on one page, as Overview draws them: what each must keep to itself.
const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), upload: vi.fn() }));
const chats = vi.hoisted(() => ({ broken: new Set<string>(), projects: new Map() }));
const files = vi.hoisted(() => ({ upload: vi.fn() }));

vi.mock("@/lib/api-client", () => ({
  apiClient: { ...api, patch: vi.fn(), put: vi.fn(), delete: vi.fn() },
  ApiError: class extends Error {},
}));
vi.mock("@/lib/file-api", async (original) => ({
  ...(await original<typeof import("@/lib/file-api")>()),
  uploadFile: files.upload,
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));
vi.mock("@/hooks/use-websocket", () => ({
  useWebSocket: () => ({
    isConnected: true,
    connect: vi.fn(),
    disconnect: vi.fn(),
    sendMessage: vi.fn(() => true),
  }),
}));

const ME = { id: "u-1", email: "sam@example.test", full_name: "Sam" };

function answer(url: string): unknown {
  const id = /^\/conversations\/([^/?]+)/.exec(url)?.[1];
  if (url === "/users/me/ai-processing")
    return { providers: [], consented_at: "2026-01-01T00:00:00Z" };
  if (url.startsWith("/auth/me")) return { ...ME, access_token: "t-1" };
  if (url === "/conversations/background-tasks") return [];
  if (url === "/me/permissions")
    return { organization_id: "org-1", role: "member", is_app_admin: false, permissions: [] };
  if (url === "/agents")
    return {
      items: [{ id: "a-1", name: "Chief", slug: "chief", status: "published", can_run: true }],
      total: 1,
    };
  if (id === undefined) return { items: [], total: 0 };
  if (chats.broken.has(id)) throw new Error("no answer");
  if (url.endsWith("/metadata"))
    return { id, user_id: ME.id, title: id, project_id: chats.projects.get(id) ?? null };
  if (url.includes("/messages"))
    return {
      items: [
        {
          id: `${id}-1`,
          conversation_id: id,
          role: "assistant",
          content: `Hello from ${id}`,
          created_at: "2026-12-24T10:00:00Z",
        },
      ],
      total: 1,
    };
  return { items: [], total: 0 };
}

function showBoth({ opened = "task", onOpen = vi.fn() } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <NextIntlClientProvider locale="en" messages={messages}>
      <QueryClientProvider client={client}>
        <section aria-label="left">
          <OverviewChat
            scope="s"
            conversationId="home"
            agentId="a-1"
            guardId="left"
            onOpen={onOpen}
          />
        </section>
        <section aria-label="right">
          <OverviewChat scope="s" conversationId={opened} guardId="right" onOpen={onOpen} />
        </section>
      </QueryClientProvider>
    </NextIntlClientProvider>,
  );
  const side = (name: string) => screen.getByRole("region", { name });
  return { left: side("left"), right: side("right"), onOpen };
}

function drop(on: Element, file: File) {
  const event = new Event("drop", { bubbles: true, cancelable: true });
  Object.defineProperty(event, "dataTransfer", { value: { types: ["Files"], files: [file] } });
  act(() => void on.dispatchEvent(event));
}

beforeEach(() => {
  vi.clearAllMocks();
  chats.broken.clear();
  chats.projects.clear();
  api.get.mockImplementation(async (url: string) => answer(url));
  files.upload.mockResolvedValue({
    id: "f-1",
    filename: "plan.txt",
    mime_type: "text/plain",
    size: 1,
    file_type: "text",
    preview: "",
  });
  useAuthStore.setState({ accessToken: "t-1", user: ME as never, sessionOwnerId: ME.id });
  useOrgStore.setState({ activeOrgId: "org-1" });
  useComposerIntentStore.setState({ intent: null, shared: null });
});

it("keeps a file dropped on one chat out of the other", async () => {
  const { left, right } = showBoth();
  await within(left).findByText("Hello from home");
  drop(await within(right).findByText("Hello from task"), new File(["x"], "plan.txt"));
  await waitFor(() => expect(files.upload).toHaveBeenCalledTimes(1));
  expect(await within(right).findByText("plan.txt")).toBeInTheDocument();
  expect(within(left).queryByText("plan.txt")).toBeNull();
});

it("leaves what another app shared for the main chat", async () => {
  const shared = { id: 1, files: [], text: "From my phone" };
  useComposerIntentStore.setState({ shared });
  const { left } = showBoth();
  await within(left).findByText("Hello from home");
  expect(useComposerIntentStore.getState().shared).toBe(shared);
  expect(screen.queryByText("From my phone")).toBeNull();
});

it("shows a project's chat and says where to write in it", async () => {
  chats.projects.set("plan", "p-1");
  const { left, right } = showBoth({ opened: "plan" });
  await within(right).findByText("Hello from plan");
  expect(await within(right).findByText(/belongs to a project or a team room/)).toBeVisible();
  expect(within(right).queryByRole("textbox")).toBeNull();
  expect(within(left).getByRole("textbox")).toBeInTheDocument();
});

it("says a chat could not be opened, and opens it on another try", async () => {
  chats.broken.add("task");
  const { right } = showBoth();
  expect(await within(right).findByText("This chat could not be opened.")).toBeVisible();
  chats.broken.clear();
  fireEvent.click(within(right).getByRole("button", { name: "Retry" }));
  expect(await within(right).findByText("Hello from task")).toBeInTheDocument();
});

it("opens a copy made in a chat beside it, and stays with its own", async () => {
  api.post.mockImplementation(async (url: string) =>
    url === "/conversations/home/fork" ? { id: "copy", user_id: ME.id, title: "Copy" } : {},
  );
  const { left, onOpen } = showBoth();
  await within(left).findByText("Hello from home");
  const menus = await within(left).findAllByRole("button", { name: "More actions" });
  await userEvent.click(menus.at(-1)!);
  await userEvent.click(
    await screen.findByRole("menuitem", { name: "Fork into a new conversation" }),
  );
  await waitFor(() => expect(onOpen).toHaveBeenCalledWith("copy"));
  expect(await within(left).findByText("Hello from home")).toBeInTheDocument();
});
