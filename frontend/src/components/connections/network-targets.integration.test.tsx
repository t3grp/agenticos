import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiClient } from "@/lib/api-client";
import { useAuthStore, useOrgStore } from "@/stores";
import type { NetworkConnection, NetworkTarget } from "@/types/network-connections";
import { NetworkDevicesTabs } from "./network-devices-tabs";
import { NetworkTargetAdmin } from "./network-target-admin";
import { networkTargetOpenUrl, SharedNetworkTargets } from "./network-target-shared";

const permissionState = vi.hoisted(() => ({ manageScope: "shared", canUse: true }));
vi.mock("@/lib/api-client", () => ({
  apiClient: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));
vi.mock("@/hooks/use-permissions", () => ({
  usePermissions: () => ({
    isLoaded: true,
    can: (permission: string) =>
      permission === "networks:view" ||
      (permission === "networks:use" && permissionState.canUse) ||
      (permission === "networks:manage" && permissionState.manageScope !== "none"),
    scopeOf: () => permissionState.manageScope as "none" | "own" | "shared" | "team" | "all",
  }),
}));

const ORG_CONNECTION: NetworkConnection = {
  id: "conn-org",
  organization_id: "org-1",
  owner_user_id: null,
  scope: "org",
  name: "Office tailnet",
  desired_state: "active",
  auth_state: "authenticated",
  runtime_state: "running",
  cleanup_state: "none",
  tailnet_name: "office.ts.net",
  node_id: "node-1",
  last_seen_at: null,
  last_error_code: null,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  can_manage: true,
  peers: [
    {
      id: "peer-1",
      hostname: "nas",
      dns_name: "nas.office.ts.net",
      ips: ["100.64.0.2"],
      online: true,
      os: "linux",
    },
  ],
};

const TARGET: NetworkTarget = {
  id: "target-1",
  organization_id: "org-1",
  connection_id: "conn-org",
  owner_user_id: null,
  visibility: "private",
  peer_id: "peer-1",
  hostname: "nas",
  dns_name: "nas.office.ts.net",
  service_type: "https",
  port: 8443,
  path_prefix: "/api",
  allowed_actions: ["probe", "open", "request"],
  label: "NAS API",
  can_use: true,
  can_manage: true,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

let sharedTargets: NetworkTarget[];
let connectionTargets: NetworkTarget[];
let probeResult: { reachable: boolean; status: number | null; truncated: boolean };

function mount(node: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  permissionState.manageScope = "shared";
  permissionState.canUse = true;
  window.history.replaceState(null, "", "/connectors/devices");
  useAuthStore.setState({
    user: { id: "user-1", email: "one@example.test", is_active: true, created_at: "2026-01-01" },
  });
  useOrgStore.setState({ activeOrgId: "org-1" });
  sharedTargets = [TARGET];
  connectionTargets = [TARGET];
  probeResult = { reachable: true, status: 200, truncated: false };
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText: vi.fn().mockResolvedValue(undefined) },
  });

  vi.mocked(apiClient.get).mockImplementation(async (url) => {
    if (url === "/network-connections")
      return { items: [ORG_CONNECTION], total: 1, available: true };
    if (url === "/network-targets") return { items: sharedTargets, total: sharedTargets.length };
    if (url === "/network-connections/conn-org/targets")
      return { items: connectionTargets, total: connectionTargets.length };
    if (url === "/network-connections/conn-org/peers")
      return { items: ORG_CONNECTION.peers, observed_at: null };
    if (
      url === "/network-targets/target-1/sharing" ||
      url === "/network-connections/conn-org/sharing"
    )
      return {
        resource_type: url.includes("targets") ? "network_target" : "network_connection",
        resource_id: url.includes("targets") ? "target-1" : "conn-org",
        owner_user_id: null,
        visibility: "private",
        grants: [
          {
            id: "grant-1",
            subject_user_id: null,
            subject_email: null,
            subject_group_id: "group-ops",
            subject_group_name: "Ops",
            resource_type: "network_target",
            resource_id: "target-1",
            level: "use",
          },
        ],
      };
    if (url.startsWith("/orgs/org-1/members"))
      return {
        items: [
          {
            id: "m-1",
            organization_id: "org-1",
            user_id: "user-2",
            role: "member",
            is_app_admin: false,
            email: "sam@example.test",
            full_name: "Sam",
            avatar_url: null,
            avatar_color: null,
            joined_at: "2026-01-01T00:00:00Z",
            source: "manual",
          },
        ],
        total: 1,
      };
    if (url === "/orgs/org-1/groups")
      return {
        items: [
          {
            id: "group-ops",
            organization_id: "org-1",
            name: "Ops",
            description: null,
            icon: null,
            member_count: 2,
            created_at: "2026-01-01T00:00:00Z",
          },
          {
            id: "group-dev",
            organization_id: "org-1",
            name: "Dev",
            description: null,
            icon: null,
            member_count: 4,
            created_at: "2026-01-01T00:00:00Z",
          },
        ],
        total: 2,
      };
    throw new Error(`Unexpected GET ${url}`);
  });
  vi.mocked(apiClient.post).mockImplementation(async (url, body) => {
    if (url === "/network-targets/target-1/probe") return probeResult;
    if (url === "/network-connections/conn-org/targets") {
      const created = { ...TARGET, id: "target-2", ...(body as object) } as NetworkTarget;
      connectionTargets = [...connectionTargets, created];
      return created;
    }
    throw new Error(`Unexpected POST ${url}`);
  });
  vi.mocked(apiClient.put).mockResolvedValue({});
  vi.mocked(apiClient.delete).mockImplementation(async (url) => {
    if (url === "/network-connections/conn-org/targets/target-1") connectionTargets = [];
    return undefined;
  });
});

describe("shared network targets", () => {
  it("groups granted targets by connection and probes, opens and copies", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    mount(<SharedNetworkTargets />);

    expect(await screen.findByRole("heading", { name: "Office tailnet" })).toBeVisible();
    expect(screen.getByText("NAS API")).toBeVisible();
    expect(screen.getByText("HTTPS · port 8443")).toBeVisible();
    expect(screen.getByText("Online")).toBeVisible();

    const open = screen.getByRole("link", { name: /Open \(tailnet address\)/ });
    expect(open).toHaveAttribute("href", "https://nas.office.ts.net:8443/api");
    expect(open).toHaveAttribute("target", "_blank");
    expect(open.getAttribute("rel")).toContain("noopener");

    await user.click(screen.getByRole("button", { name: "Test connection" }));
    expect(await screen.findByText(/Reachable · HTTP 200 · \d+ ms/)).toBeVisible();
    expect(apiClient.post).toHaveBeenCalledWith("/network-targets/target-1/probe");

    await user.click(screen.getByRole("button", { name: "Copy target ID" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("target-1"));
  });

  it("shows unreachable and empty states without inventing access", async () => {
    const user = userEvent.setup();
    probeResult = { reachable: false, status: null, truncated: false };
    const { unmount } = mount(<SharedNetworkTargets />);
    await user.click(await screen.findByRole("button", { name: "Test connection" }));
    expect(await screen.findByText(/Not reachable · \d+ ms/)).toBeVisible();
    unmount();

    sharedTargets = [];
    mount(<SharedNetworkTargets />);
    expect(await screen.findByText("Nothing shared with you yet")).toBeVisible();
  });

  it("only builds an open URL for a pinned https target", () => {
    expect(networkTargetOpenUrl(TARGET)).toBe("https://nas.office.ts.net:8443/api");
    expect(networkTargetOpenUrl({ ...TARGET, service_type: "http" })).toBeNull();
    expect(networkTargetOpenUrl({ ...TARGET, allowed_actions: ["probe"] })).toBeNull();
    expect(networkTargetOpenUrl({ ...TARGET, dns_name: "nas.office.ts.net@evil.test" })).toBeNull();
    expect(networkTargetOpenUrl({ ...TARGET, path_prefix: "//evil.test" })).toBeNull();
    expect(networkTargetOpenUrl({ ...TARGET, path_prefix: "/../admin" })).toBeNull();
    expect(networkTargetOpenUrl({ ...TARGET, dns_name: null, path_prefix: null })).toBeNull();
  });
});

describe("org admin", () => {
  it("creates a target from the peer picker with the chosen actions", async () => {
    const user = userEvent.setup();
    mount(<NetworkTargetAdmin />);

    expect(await screen.findByText("Office tailnet")).toBeVisible();
    expect(await screen.findByRole("table")).toHaveTextContent("NAS API");
    await user.click(screen.getByRole("button", { name: "Add service" }));

    await user.click(await screen.findByLabelText("Device"));
    await user.click(await screen.findByRole("option", { name: /nas/ }));
    await user.type(screen.getByLabelText("Label"), "Warehouse API");
    await user.click(screen.getByLabelText("Open"));
    await user.type(screen.getByLabelText(/Path prefix/), "/v1");
    await user.click(screen.getByRole("button", { name: "Create service" }));

    await waitFor(() =>
      expect(apiClient.post).toHaveBeenCalledWith("/network-connections/conn-org/targets", {
        peer_id: "peer-1",
        hostname: "nas",
        dns_name: "nas.office.ts.net",
        service_type: "https",
        port: 443,
        path_prefix: "/v1",
        allowed_actions: ["probe", "open"],
        label: "Warehouse API",
      }),
    );
    await waitFor(() => expect(screen.getByRole("table")).toHaveTextContent("Warehouse API"));
  });

  it("shares a target at use/edit only and revokes an existing grant", async () => {
    const user = userEvent.setup();
    mount(<NetworkTargetAdmin />);
    await user.click(await screen.findByRole("button", { name: "Share NAS API" }));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Share NAS API")).toBeVisible();
    expect(await within(dialog).findByText("Ops")).toBeVisible();
    // Default level for a new network share is Can use, never Can view.
    expect(within(dialog).getByLabelText("Access")).toHaveTextContent("Can use");

    await user.click(within(dialog).getByRole("combobox", { name: /Add a person or group/ }));
    await user.click(await screen.findByRole("option", { name: "Dev" }));
    await user.click(within(dialog).getByRole("button", { name: "Share" }));
    await waitFor(() =>
      expect(apiClient.put).toHaveBeenCalledWith("/network-targets/target-1/sharing/grants", {
        subject_group_id: "group-dev",
        level: "use",
      }),
    );

    await user.click(within(dialog).getByRole("button", { name: /Remove Ops/ }));
    await waitFor(() =>
      expect(apiClient.delete).toHaveBeenCalledWith(
        "/network-targets/target-1/sharing/group-grants/group-ops",
      ),
    );
  });

  it("deletes a target only after confirmation", async () => {
    const user = userEvent.setup();
    mount(<NetworkTargetAdmin />);
    await user.click(await screen.findByRole("button", { name: "Delete NAS API" }));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Delete NAS API?")).toBeVisible();
    expect(apiClient.delete).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));

    await waitFor(() =>
      expect(apiClient.delete).toHaveBeenCalledWith(
        "/network-connections/conn-org/targets/target-1",
      ),
    );
    expect(await screen.findByText("No services named on this connection yet.")).toBeVisible();
  });
});

describe("devices tabs", () => {
  it("syncs the tab to the URL and hides Org admin from a plain member", async () => {
    const user = userEvent.setup();
    permissionState.manageScope = "own";
    sharedTargets = [{ ...TARGET, can_manage: false }];
    mount(<NetworkDevicesTabs />);

    expect(await screen.findByRole("tab", { name: "My devices" })).toBeVisible();
    expect(screen.getByRole("tab", { name: "Shared with me" })).toBeVisible();
    await waitFor(() => expect(screen.queryByRole("tab", { name: "Org admin" })).toBeNull());

    await user.click(screen.getByRole("tab", { name: "Shared with me" }));
    expect(await screen.findByText("NAS API")).toBeVisible();
    expect(window.location.search).toContain("tab=shared");
  });

  it("shows Org admin to a shared-scope manager", async () => {
    const user = userEvent.setup();
    mount(<NetworkDevicesTabs />);
    await user.click(await screen.findByRole("tab", { name: "Org admin" }));
    expect(await screen.findByText("Organization services")).toBeVisible();
    expect(window.location.search).toContain("tab=admin");
  });
});
