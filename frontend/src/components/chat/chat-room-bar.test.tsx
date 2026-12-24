import { render as draw, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactElement } from "react";

import { ChatRoomBar } from "./chat-room-bar";
import { useOrgStore } from "@/stores";
import type { ChatPerson } from "@/types";

vi.mock("./share-dialog", () => ({
  ShareDialog: ({ open }: { open: boolean }) => (open ? <div role="dialog">share</div> : null),
}));
const http = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock("@/lib/api-client", () => ({ apiClient: http }));
vi.mock("@/hooks/use-permissions", () => ({ usePermissions: () => ({ can: () => true }) }));

function person(id: string, name: string): ChatPerson {
  return { user_id: id, name, has_avatar: false, avatar_color: null };
}

const ME = person("me", "Kacper");

function render(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return draw(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  useOrgStore.setState({ activeOrgId: "org-1" });
  http.get.mockResolvedValue({
    items: [
      { user_id: "a", state: "focus", until: "2026-12-09T14:00:00Z", text: null },
      { user_id: "b", state: "available" },
    ],
  });
});

describe("ChatRoomBar", () => {
  it("keeps participant and sharing controls available when the reader is alone", () => {
    render(<ChatRoomBar conversationId="c-1" present={[ME]} meId="me" canShare />);
    expect(screen.getByRole("button", { name: "Participants" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Share" })).toBeEnabled();
    expect(screen.queryByText(/is here too/)).toBeNull();
  });

  it("names the one other person here and opens the owner's sharing controls", async () => {
    render(
      <ChatRoomBar conversationId="c-1" present={[ME, person("a", "Anna")]} meId="me" canShare />,
    );
    expect(screen.getByText("Anna is here too")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Share" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("shows each face's own presence rather than a dot that is always green", async () => {
    render(
      <ChatRoomBar
        conversationId="c-1"
        present={[ME, person("a", "Anna"), person("b", "Ola")]}
        meId="me"
        canShare={false}
      />,
    );

    await waitFor(() =>
      expect(document.querySelector('[data-presence="focus"]')).toBeInTheDocument(),
    );
    expect(document.querySelector('[data-presence="available"]')).toBeInTheDocument();
    expect(http.get).toHaveBeenCalledTimes(1);
  });

  it("names the one other person here, offering their card beside the controls", () => {
    render(
      <ChatRoomBar
        conversationId="c-1"
        present={[ME, person("a", "Anna")]}
        meId="me"
        canShare={false}
      />,
    );
    expect(screen.getByText("Anna is here too")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show Anna's card" })).toBeInTheDocument();
  });

  it("counts a crowd past its faces without offering sharing to a guest", () => {
    const crowd = ["Anna", "Ola", "Piotr", "Ewa", "Jan"].map((name) => person(name, name));
    render(
      <ChatRoomBar conversationId="c-1" present={[ME, ...crowd]} meId="me" canShare={false} />,
    );

    expect(screen.getByText("5 people are here with you")).toBeInTheDocument();
    expect(screen.getByText("+1")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Share" })).toBeNull();
    expect(screen.getByRole("button", { name: "Participants" })).toBeEnabled();
  });
});
