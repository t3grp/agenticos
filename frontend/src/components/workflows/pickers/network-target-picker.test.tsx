import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { listSharedNetworkTargets } from "@/lib/network-connections-api";
import type { NetworkTarget } from "@/types/network-connections";
import { NetworkTargetPicker } from "./network-target-picker";

vi.mock("@/lib/network-connections-api", () => ({ listSharedNetworkTargets: vi.fn() }));

const list = vi.mocked(listSharedNetworkTargets);

function target(overrides: Partial<NetworkTarget> = {}): NetworkTarget {
  return {
    id: "nt-1",
    organization_id: "org-1",
    connection_id: "conn-1",
    owner_user_id: null,
    visibility: "org",
    peer_id: "peer-1",
    hostname: "api.internal",
    dns_name: null,
    service_type: "https",
    port: 443,
    path_prefix: null,
    allowed_actions: [],
    label: "Internal API",
    can_use: true,
    can_manage: false,
    created_at: "2026-12-14T00:00:00Z",
    updated_at: "2026-12-14T00:00:00Z",
    ...overrides,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  list.mockResolvedValue({ items: [target()], total: 1 });
});

describe("NetworkTargetPicker", () => {
  it("offers only usable HTTP, HTTPS and MCP targets, and stores the id alone", async () => {
    list.mockResolvedValue({
      items: [
        target(),
        target({ id: "nt-2", label: "Shell", service_type: "ssh", hostname: "box.internal" }),
        target({ id: "nt-3", label: "Not shared", can_use: false }),
        target({ id: "nt-4", label: "Tools", service_type: "mcp", hostname: "mcp.internal" }),
      ],
      total: 4,
    });
    const onChange = vi.fn();
    render(<NetworkTargetPicker value={null} onChange={onChange} />);

    await userEvent.click(screen.getByRole("combobox", { name: "Network target" }));
    expect(await screen.findByRole("option", { name: /Internal API/ })).toBeTruthy();
    expect(screen.getByRole("option", { name: /Tools/ })).toBeTruthy();
    expect(screen.queryByRole("option", { name: /Shell/ })).toBeNull();
    expect(screen.queryByRole("option", { name: /Not shared/ })).toBeNull();

    await userEvent.click(screen.getByRole("option", { name: /Tools/ }));
    expect(onChange).toHaveBeenCalledWith("nt-4");
  });

  it("does not call a still-shared selection orphaned", async () => {
    render(<NetworkTargetPicker value="nt-1" onChange={vi.fn()} />);

    expect(await screen.findByRole("combobox", { name: "Network target" })).toHaveTextContent(
      "Internal API",
    );
    expect(screen.queryByText(/no longer shared with you/)).toBeNull();
    expect(screen.queryByText(/No HTTP, HTTPS or MCP target is shared/)).toBeNull();
  });

  it("says when nothing is shared, and when the named target no longer is", async () => {
    list.mockResolvedValue({ items: [], total: 0 });
    render(
      <NetworkTargetPicker value="gone" onChange={vi.fn()} label="Destination" error="Pick one" />,
    );

    expect(await screen.findByText(/No HTTP, HTTPS or MCP target is shared/)).toBeTruthy();
    expect(screen.getByText(/no longer shared with you/)).toBeTruthy();
    expect(screen.getByText("Pick one")).toBeTruthy();
    expect(screen.getByRole("combobox", { name: "Destination" })).toBeTruthy();
  });

  it("a failed list reads as nothing shared rather than spinning", async () => {
    list.mockRejectedValue(new Error("offline"));
    render(<NetworkTargetPicker value={null} onChange={vi.fn()} disabled />);

    expect(await screen.findByText(/No HTTP, HTTPS or MCP target is shared/)).toBeTruthy();
    expect(screen.getByRole("combobox", { name: "Network target" })).toBeDisabled();
  });

  it("aborts its request on unmount and ignores the refusal that follows", async () => {
    let refuse!: (error: Error) => void;
    list.mockReturnValue(
      new Promise((_resolve, reject) => {
        refuse = reject;
      }),
    );
    const view = render(<NetworkTargetPicker value={null} onChange={vi.fn()} />);
    const signal = list.mock.calls[0]![0] as AbortSignal;

    view.unmount();
    expect(signal.aborted).toBe(true);
    await act(async () => refuse(new Error("aborted")));
    await waitFor(() => expect(screen.queryByText(/No HTTP/)).toBeNull());
  });
});
