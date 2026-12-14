import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";

import { apiClient } from "@/lib/api-client";
import { getProject } from "@/lib/projects-api";
import { useAgentSelectionStore, useConversationStore } from "@/stores";
import { act } from "@testing-library/react";
import { useWorkOnStore, type LocalTarget } from "@/stores/work-on-store";
import { useChatProject } from "./chat-project";
import { ProjectChip } from "./project-chip";

const desktop = vi.hoisted(() => ({ enabled: false, folder: null as LocalTarget | null }));
vi.mock("@/hooks/use-shell", () => ({
  useShell: () => (desktop.enabled ? { platform: "macos" } : null),
}));
vi.mock("@/hooks/use-project-folder", () => ({
  useProjectFolder: (id: string | null) => ({
    target: desktop.folder,
    available: true,
    scopeKey: id ? `alice:org:${id}` : null,
  }),
}));
vi.mock("next/navigation", () => ({
  redirect: vi.fn(),
  permanentRedirect: vi.fn(),
}));
vi.mock("@/lib/api-client", () => ({ apiClient: { get: vi.fn(), patch: vi.fn() } }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/projects-api", async (original) => ({
  ...(await original<typeof import("@/lib/projects-api")>()),
  getProject: vi.fn(),
}));
vi.mock("@/components/projects/project-picker-dialog", () => ({
  ProjectPickerDialog: ({
    open,
    onPick,
  }: {
    open: boolean;
    onPick: (project: { id: string; default_agent_id: string | null } | null) => void;
  }) =>
    open ? (
      <div>
        <button onClick={() => onPick({ id: "p-2", default_agent_id: "a-9" })}>pick</button>
        <button onClick={() => onPick({ id: "p-3", default_agent_id: null })}>pick bare</button>
        <button onClick={() => onPick(null)}>none</button>
      </div>
    ) : null,
}));

function Harness({
  conversationId,
  pickerOpen,
  enabled,
  readOnly,
}: {
  conversationId: string | null;
  pickerOpen: boolean;
  enabled?: boolean;
  readOnly?: boolean;
}) {
  const project = useChatProject(conversationId, enabled);
  return (
    <>
      {project && (
        <a data-testid="chat-project-name" href={`/projects/${project.id}`}>
          {project.name}
        </a>
      )}
      <ProjectChip
        conversationId={conversationId}
        enabled={enabled}
        pickerOpen={pickerOpen}
        onPickerOpenChange={vi.fn()}
        readOnly={readOnly}
      />
    </>
  );
}

function chip(
  conversationId: string | null,
  pickerOpen = false,
  options: { enabled?: boolean; readOnly?: boolean } = {},
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <Harness
        conversationId={conversationId}
        pickerOpen={pickerOpen}
        enabled={options.enabled}
        readOnly={options.readOnly}
      />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  desktop.enabled = false;
  desktop.folder = null;
  useWorkOnStore.setState({ byConversation: {}, draft: null, draftProjectKey: null });
  useConversationStore.getState().setPendingProjectId(null);
  useAgentSelectionStore.getState().select(null);
  vi.mocked(getProject).mockImplementation(
    async (id) =>
      ({
        id,
        can_use: true,
        name: id === "p-1" ? "Launch" : "Treasury",
        default_agent_id: id === "p-1" ? "a-1" : null,
      }) as never,
  );
});

describe("useChatProject", () => {
  it("drops a selected project that cannot be read", async () => {
    vi.mocked(getProject).mockRejectedValue(new Error("Project not found"));
    useConversationStore.getState().setPendingProjectId("p-gone");
    chip(null);

    await waitFor(() => expect(useConversationStore.getState().pendingProjectId).toBeNull());
    expect(screen.queryByTestId("chat-project-name")).toBeNull();
  });

  it("names the project a new chat will start in", async () => {
    useConversationStore.getState().setPendingProjectId("p-1");
    chip(null);
    expect(await screen.findByTestId("chat-project-name")).toHaveTextContent("Launch");
  });

  it("leaves the pending project from the chip, starting outside it", async () => {
    useConversationStore.getState().setPendingProjectId("p-1");
    chip(null);

    await userEvent.click(await screen.findByRole("button", { name: "Start outside Launch" }));

    expect(useConversationStore.getState().pendingProjectId).toBeNull();
  });

  it("opens the picker for an existing chat's project", async () => {
    vi.mocked(apiClient.get).mockResolvedValue({ id: "c-1", project_id: "p-2" });
    const onPickerOpenChange = vi.fn();
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <ProjectChip
          conversationId="c-1"
          pickerOpen={false}
          onPickerOpenChange={onPickerOpenChange}
        />
      </QueryClientProvider>,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Change project" }));
    expect(onPickerOpenChange).toHaveBeenCalledWith(true);
    expect(screen.queryByRole("button", { name: /Start outside/ })).not.toBeInTheDocument();
  });

  it("names nothing where a chat cannot be in a project", async () => {
    useConversationStore.getState().setPendingProjectId("p-1");
    chip(null, false, { enabled: false });
    await waitFor(() => expect(getProject).not.toHaveBeenCalled());
    expect(screen.queryByTestId("chat-project-name")).toBeNull();
  });

  it("names the project an existing chat is in", async () => {
    vi.mocked(apiClient.get).mockResolvedValue({ id: "c-1", project_id: "p-2" });
    chip("c-1");
    expect(await screen.findByTestId("chat-project-name")).toHaveTextContent("Treasury");
    expect(apiClient.get).toHaveBeenCalledWith("/conversations/c-1/metadata");
    expect(apiClient.get).not.toHaveBeenCalledWith("/conversations/c-1");
  });

  it("shows nothing for a chat outside any project", async () => {
    vi.mocked(apiClient.get).mockResolvedValue({ id: "c-1" });
    const { container } = chip("c-1");
    await waitFor(() => expect(apiClient.get).toHaveBeenCalled());
    expect(container.querySelector("a")).toBeNull();
  });

  it("puts a picked project's default agent in charge, and a cleared pick ends it", async () => {
    chip(null, true);
    await userEvent.click(screen.getByRole("button", { name: "pick" }));
    expect(useConversationStore.getState().pendingProjectId).toBe("p-2");
    expect(useAgentSelectionStore.getState().selectedAgentId).toBe("a-9");

    await userEvent.click(screen.getByRole("button", { name: "pick bare" }));
    expect(useAgentSelectionStore.getState().selectedAgentId).toBe("a-9");
    await userEvent.click(screen.getByRole("button", { name: "none" }));
    expect(useConversationStore.getState().pendingProjectId).toBeNull();
  });

  it("moves an existing chat and can remove it from the project", async () => {
    vi.mocked(apiClient.get).mockResolvedValue({ id: "c-1", project_id: "p-1" });
    vi.mocked(apiClient.patch).mockResolvedValue({ id: "c-1", project_id: "p-2" });
    chip("c-1", true);

    await userEvent.click(screen.getByRole("button", { name: "pick" }));
    await waitFor(() =>
      expect(apiClient.patch).toHaveBeenCalledWith("/conversations/c-1", { project_id: "p-2" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "none" }));
    await waitFor(() =>
      expect(apiClient.patch).toHaveBeenCalledWith("/conversations/c-1", { project_id: null }),
    );
  });

  it("shows a shared thread's project read-only when its access says so, with no move action", async () => {
    // The access result marks this thread as somebody else's; the sidebar's
    // first-50 shares list does not hold it, so only the access result can say so.
    vi.mocked(apiClient.get).mockResolvedValue({ id: "c-deep", project_id: "p-1" });
    chip("c-deep", false, { readOnly: true });

    expect((await screen.findAllByText("Launch")).length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "Change project" })).toBeNull();
    expect(apiClient.patch).not.toHaveBeenCalled();
  });

  it("keeps the current project and picker open when moving the chat is refused", async () => {
    vi.mocked(apiClient.get).mockResolvedValue({ id: "c-1", project_id: "p-1" });
    vi.mocked(apiClient.patch).mockRejectedValueOnce(new Error("Project access was removed"));
    const onPickerOpenChange = vi.fn();
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <ProjectChip conversationId="c-1" pickerOpen onPickerOpenChange={onPickerOpenChange} />
      </QueryClientProvider>,
    );
    await screen.findAllByText("Launch");
    await userEvent.click(screen.getByRole("button", { name: "pick" }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Could not move conversation"));
    expect(apiClient.patch).toHaveBeenCalledWith("/conversations/c-1", { project_id: "p-2" });
    expect(screen.getAllByText("Launch").length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "pick" })).toBeInTheDocument();
    expect(onPickerOpenChange).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
  });
});

it("inherits the approved folder for a new desktop project chat and keeps a manual Cloud override", async () => {
  desktop.enabled = true;
  desktop.folder = { folder: "/approved/project", mode: "read_only" };
  useConversationStore.getState().setPendingProjectId("p-1");
  const view = chip(null, true);
  await waitFor(() => expect(useWorkOnStore.getState().targetFor(null)).toEqual(desktop.folder));
  act(() => useWorkOnStore.getState().set(null, null));
  await userEvent.click(screen.getByRole("button", { name: "pick bare" }));
  await waitFor(() => expect(useWorkOnStore.getState().draftProjectKey).toBe("alice:org:p-3"));
  expect(useWorkOnStore.getState().targetFor(null)).toEqual(desktop.folder);
  act(() => useWorkOnStore.getState().set(null, null));
  view.rerender(
    <QueryClientProvider client={new QueryClient()}>
      <Harness conversationId={null} pickerOpen={false} />
    </QueryClientProvider>,
  );
  await screen.findByTestId("chat-project-name");
  expect(useWorkOnStore.getState().targetFor(null)).toBeNull();
});
it("does not apply a computer's project folder in a browser or to an existing conversation", async () => {
  desktop.folder = { folder: "/approved", mode: "read_only" };
  useConversationStore.getState().setPendingProjectId("p-1");
  const view = chip(null);
  await screen.findByTestId("chat-project-name");
  expect(useWorkOnStore.getState().targetFor(null)).toBeNull();
  view.unmount();
  desktop.enabled = true;
  vi.mocked(apiClient.get).mockResolvedValue({ id: "c-existing", project_id: "p-1" });
  chip("c-existing");
  await screen.findByRole("button", { name: "Change project" });
  expect(useWorkOnStore.getState().targetFor("c-existing")).toBeNull();
});

it("clears the inherited folder when a desktop draft has no project", async () => {
  desktop.enabled = true;
  useWorkOnStore.getState().applyProject("alice:org:p-old", { folder: "/old", mode: "read_only" });
  chip(null);
  await waitFor(() => expect(useWorkOnStore.getState().draftProjectKey).toBeNull());
  expect(useWorkOnStore.getState().targetFor(null)).toBeNull();
});
