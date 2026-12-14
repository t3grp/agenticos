import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  createNetworkTarget,
  deleteNetworkTarget,
  listConnectionNetworkTargets,
  listSharedNetworkTargets,
  probeNetworkTarget,
} from "@/lib/network-connections-api";
import { qk } from "@/lib/query-keys";
import { useAuthStore, useOrgStore } from "@/stores";
import type { NetworkTarget } from "@/types/network-connections";
import { useConnectionNetworkTargets, useSharedNetworkTargets } from "./use-network-targets";

const storeState = vi.hoisted(() => ({
  user: { id: "user-1" } as { id: string } | null,
  orgId: "org-1" as string | null,
}));

vi.mock("@/lib/network-connections-api", () => ({
  createNetworkTarget: vi.fn(),
  deleteNetworkTarget: vi.fn(),
  listConnectionNetworkTargets: vi.fn(),
  listSharedNetworkTargets: vi.fn(),
  probeNetworkTarget: vi.fn(),
}));
vi.mock("@/stores", () => {
  const useAuthStore = Object.assign(
    (selector: (state: { user: typeof storeState.user }) => unknown) =>
      selector({ user: storeState.user }),
    {
      getState: () => ({ user: storeState.user }),
      setState: (next: { user?: typeof storeState.user }) => {
        if ("user" in next) storeState.user = next.user ?? null;
      },
    },
  );
  const useOrgStore = Object.assign(
    (selector: (state: { activeOrgId: typeof storeState.orgId }) => unknown) =>
      selector({ activeOrgId: storeState.orgId }),
    {
      getState: () => ({ activeOrgId: storeState.orgId }),
      setState: (next: { activeOrgId?: typeof storeState.orgId }) => {
        if ("activeOrgId" in next) storeState.orgId = next.activeOrgId ?? null;
      },
    },
  );
  return { useAuthStore, useOrgStore };
});

const target: NetworkTarget = {
  id: "target-1",
  organization_id: "org-1",
  connection_id: "conn-1",
  owner_user_id: null,
  visibility: "private",
  peer_id: "peer-1",
  hostname: "nas",
  dns_name: "nas.tailnet.ts.net",
  service_type: "https",
  port: 443,
  path_prefix: "/api",
  allowed_actions: ["probe", "open"],
  label: "NAS API",
  can_use: true,
  can_manage: true,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

function wrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

function makeClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
}

beforeEach(() => {
  vi.resetAllMocks();
  storeState.user = { id: "user-1" };
  storeState.orgId = "org-1";
});

describe("useSharedNetworkTargets", () => {
  it("loads shared targets, refreshes and probes through the guarded scope", async () => {
    vi.mocked(listSharedNetworkTargets).mockResolvedValue({ items: [target], total: 1 });
    vi.mocked(probeNetworkTarget).mockResolvedValue({
      reachable: true,
      status: 200,
      truncated: false,
    });
    const { result } = renderHook(() => useSharedNetworkTargets(true), {
      wrapper: wrapper(makeClient()),
    });

    await waitFor(() => expect(result.current.targets).toEqual([target]));
    expect(result.current.total).toBe(1);
    await act(async () => {
      await result.current.refresh();
    });
    await act(async () => {
      await expect(result.current.probe(target.id)).resolves.toEqual({
        reachable: true,
        status: 200,
        truncated: false,
      });
    });
    expect(listSharedNetworkTargets).toHaveBeenCalledWith(expect.any(AbortSignal));
    expect(probeNetworkTarget).toHaveBeenCalledWith(target.id);
  });

  it("does not fetch while disabled and refuses after the scope changes", async () => {
    const { result } = renderHook(() => useSharedNetworkTargets(false), {
      wrapper: wrapper(makeClient()),
    });
    expect(result.current.targets).toEqual([]);
    expect(listSharedNetworkTargets).not.toHaveBeenCalled();

    act(() => useOrgStore.setState({ activeOrgId: "org-2" }));
    await expect(result.current.probe(target.id)).rejects.toMatchObject({ name: "AbortError" });
    expect(probeNetworkTarget).not.toHaveBeenCalled();
  });

  it("refuses a result that lands after the organization changed", async () => {
    let land!: (value: { reachable: boolean; status: number; truncated: boolean }) => void;
    vi.mocked(listSharedNetworkTargets).mockResolvedValue({ items: [target], total: 1 });
    vi.mocked(probeNetworkTarget).mockReturnValue(
      new Promise((resolve) => {
        land = resolve;
      }),
    );
    const { result } = renderHook(() => useSharedNetworkTargets(true), {
      wrapper: wrapper(makeClient()),
    });
    await waitFor(() => expect(result.current.targets).toEqual([target]));

    const probing = result.current.probe(target.id);
    // The request must be in flight before the scope moves, or the refusal
    // is the pre-flight check and the landing result is never judged.
    await waitFor(() => expect(probeNetworkTarget).toHaveBeenCalledWith(target.id));
    act(() => useOrgStore.setState({ activeOrgId: "org-2" }));
    land({ reachable: true, status: 200, truncated: false });

    await expect(probing).rejects.toMatchObject({ name: "AbortError" });
  });

  it("with nobody signed in and no organization, fetches nothing and refuses to probe", async () => {
    act(() => useAuthStore.setState({ user: null }));
    act(() => useOrgStore.setState({ activeOrgId: null }));
    const { result } = renderHook(() => useSharedNetworkTargets(true), {
      wrapper: wrapper(makeClient()),
    });

    expect(result.current.targets).toEqual([]);
    expect(result.current.total).toBe(0);
    expect(listSharedNetworkTargets).not.toHaveBeenCalled();
    await expect(result.current.probe(target.id)).rejects.toMatchObject({ name: "AbortError" });
    expect(probeNetworkTarget).not.toHaveBeenCalled();
  });
});

describe("useConnectionNetworkTargets", () => {
  it("creates and deletes, invalidating the connection and shared lists", async () => {
    vi.mocked(listConnectionNetworkTargets).mockResolvedValue({ items: [target], total: 1 });
    vi.mocked(createNetworkTarget).mockResolvedValue(target);
    vi.mocked(deleteNetworkTarget).mockResolvedValue(undefined);
    const client = makeClient();
    const invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue(undefined);
    const { result } = renderHook(() => useConnectionNetworkTargets("conn-1", true), {
      wrapper: wrapper(client),
    });

    await waitFor(() => expect(result.current.targets).toEqual([target]));
    const input = {
      peer_id: "peer-1",
      hostname: "nas",
      dns_name: "nas.tailnet.ts.net",
      service_type: "https" as const,
      port: 443,
      path_prefix: "/api",
      allowed_actions: ["probe" as const],
      label: "NAS API",
    };
    await act(async () => {
      await result.current.create(input);
    });
    await act(async () => {
      await result.current.remove(target.id);
    });
    await act(async () => {
      await result.current.refresh();
    });

    expect(createNetworkTarget).toHaveBeenCalledWith("conn-1", input);
    expect(deleteNetworkTarget).toHaveBeenCalledWith("conn-1", target.id);
    expect(invalidate).toHaveBeenCalledWith({
      queryKey: qk.networkTargets.byConnection("user-1", "org-1", "conn-1"),
    });
    expect(invalidate).toHaveBeenCalledWith({
      queryKey: qk.networkTargets.shared("user-1", "org-1"),
    });
  });

  it("refuses a create that lands after the organization changed", async () => {
    let land!: (value: NetworkTarget) => void;
    vi.mocked(listConnectionNetworkTargets).mockResolvedValue({ items: [target], total: 1 });
    vi.mocked(createNetworkTarget).mockReturnValue(
      new Promise((resolve) => {
        land = resolve;
      }),
    );
    const client = makeClient();
    const invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue(undefined);
    const { result } = renderHook(() => useConnectionNetworkTargets("conn-1", true), {
      wrapper: wrapper(client),
    });
    await waitFor(() => expect(result.current.targets).toEqual([target]));

    const creating = result.current.create({
      peer_id: "peer-1",
      hostname: "nas",
      dns_name: null,
      service_type: "https",
      port: 443,
      path_prefix: null,
      allowed_actions: ["probe"],
      label: "NAS API",
    });
    await waitFor(() => expect(createNetworkTarget).toHaveBeenCalled());
    act(() => useOrgStore.setState({ activeOrgId: "org-2" }));
    land(target);

    await expect(creating).rejects.toMatchObject({ name: "AbortError" });
    expect(invalidate).not.toHaveBeenCalled();
  });

  it("refuses writes and skips invalidation once the scope is gone", async () => {
    vi.mocked(createNetworkTarget).mockResolvedValue(target);
    const client = makeClient();
    const invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue(undefined);
    const { result } = renderHook(() => useConnectionNetworkTargets("conn-1", false), {
      wrapper: wrapper(client),
    });

    act(() => useAuthStore.setState({ user: null }));
    await expect(
      result.current.create({
        peer_id: "peer-1",
        hostname: "nas",
        dns_name: null,
        service_type: "tcp",
        port: 8080,
        path_prefix: null,
        allowed_actions: ["probe"],
        label: "Raw",
      }),
    ).rejects.toMatchObject({ name: "AbortError" });
    expect(createNetworkTarget).not.toHaveBeenCalled();
    expect(invalidate).not.toHaveBeenCalled();
  });

  it("with nobody signed in and no organization, fetches nothing and refuses writes", async () => {
    act(() => useAuthStore.setState({ user: null }));
    act(() => useOrgStore.setState({ activeOrgId: null }));
    const { result } = renderHook(() => useConnectionNetworkTargets("conn-1", true), {
      wrapper: wrapper(makeClient()),
    });

    expect(result.current.targets).toEqual([]);
    expect(result.current.total).toBe(0);
    expect(listConnectionNetworkTargets).not.toHaveBeenCalled();
    await expect(result.current.remove(target.id)).rejects.toMatchObject({ name: "AbortError" });
    expect(deleteNetworkTarget).not.toHaveBeenCalled();
  });

  it("skips invalidation when the scope changes after the write lands but before it runs", async () => {
    vi.mocked(listConnectionNetworkTargets).mockResolvedValue({ items: [target], total: 1 });
    // The organization switch lands in the one window the guarded write
    // cannot judge: after its own post-write scope check has passed, before
    // the success handler invalidates. Two queued microtasks place it there
    // deterministically - the first runs ahead of that check, the second
    // behind it and ahead of the success handler.
    vi.mocked(createNetworkTarget).mockImplementation(async () => {
      queueMicrotask(() => queueMicrotask(() => useOrgStore.setState({ activeOrgId: "org-2" })));
      return target;
    });
    const client = makeClient();
    const invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue(undefined);
    const { result } = renderHook(() => useConnectionNetworkTargets("conn-1", true), {
      wrapper: wrapper(client),
    });
    await waitFor(() => expect(result.current.targets).toEqual([target]));

    await act(async () => {
      await expect(
        result.current.create({
          peer_id: "peer-1",
          hostname: "nas",
          dns_name: null,
          service_type: "https",
          port: 443,
          path_prefix: null,
          allowed_actions: ["probe"],
          label: "NAS API",
        }),
      ).resolves.toEqual(target);
    });

    expect(invalidate).not.toHaveBeenCalled();
  });
});
