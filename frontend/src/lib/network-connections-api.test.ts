import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiClient } from "@/lib/api-client";
import {
  createNetworkTarget,
  deleteNetworkTarget,
  listConnectionNetworkTargets,
  listNetworkPeers,
  listSharedNetworkTargets,
  probeNetworkTarget,
  pauseNetworkConnection,
  refreshNetworkConnection,
  revokeNetworkConnection,
} from "./network-connections-api";

vi.mock("@/lib/api-client", () => ({
  apiClient: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}));

beforeEach(() => vi.clearAllMocks());

describe("network connection actions", () => {
  it("lists peers with the caller's abort signal", async () => {
    const signal = new AbortController().signal;
    const peers = { items: [], observed_at: null };
    vi.mocked(apiClient.get).mockResolvedValue(peers);

    await expect(listNetworkPeers("conn/1", signal)).resolves.toEqual(peers);

    expect(apiClient.get).toHaveBeenCalledWith("/network-connections/conn%2F1/peers", { signal });
  });

  it.each([
    ["refresh", refreshNetworkConnection],
    ["pause", pauseNetworkConnection],
    ["revoke", revokeNetworkConnection],
  ])("posts the %s action to the encoded connection route", async (action, run) => {
    const connection = { id: "conn/1" };
    vi.mocked(apiClient.post).mockResolvedValue(connection);

    await expect(run("conn/1")).resolves.toEqual(connection);

    expect(apiClient.post).toHaveBeenCalledWith(`/network-connections/conn%2F1/${action}`);
  });
});

describe("network target routes (#485)", () => {
  it("lists shared and per-connection targets with bounded pages", async () => {
    const signal = new AbortController().signal;
    vi.mocked(apiClient.get).mockResolvedValue({ items: [], total: 0 });

    await listSharedNetworkTargets(signal);
    await listConnectionNetworkTargets("conn/1", signal);

    expect(apiClient.get).toHaveBeenNthCalledWith(1, "/network-targets", {
      params: { skip: "0", limit: "100" },
      signal,
    });
    expect(apiClient.get).toHaveBeenNthCalledWith(2, "/network-connections/conn%2F1/targets", {
      params: { skip: "0", limit: "100" },
      signal,
    });
  });

  it("creates, probes and deletes through the encoded routes", async () => {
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
    vi.mocked(apiClient.post).mockResolvedValue({ id: "target-1" });
    vi.mocked(apiClient.delete).mockResolvedValue(undefined);

    await createNetworkTarget("conn/1", input);
    await probeNetworkTarget("target/1");
    await deleteNetworkTarget("conn/1", "target/1");

    expect(apiClient.post).toHaveBeenNthCalledWith(
      1,
      "/network-connections/conn%2F1/targets",
      input,
    );
    expect(apiClient.post).toHaveBeenNthCalledWith(2, "/network-targets/target%2F1/probe");
    expect(apiClient.delete).toHaveBeenCalledWith(
      "/network-connections/conn%2F1/targets/target%2F1",
    );
  });
});
