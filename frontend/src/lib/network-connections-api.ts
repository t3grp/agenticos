import { apiClient } from "@/lib/api-client";
import type {
  NetworkConnection,
  NetworkConnectionList,
  NetworkConnectionScope,
  NetworkEnrollment,
  NetworkPeerList,
  NetworkTarget,
  NetworkTargetCreateInput,
  NetworkTargetList,
  NetworkTargetProbe,
} from "@/types/network-connections";

const ROOT = "/network-connections";

export async function listNetworkConnections(
  skip: number,
  limit: number,
  signal?: AbortSignal,
): Promise<NetworkConnectionList> {
  return apiClient.get<NetworkConnectionList>(ROOT, {
    params: { skip: String(skip), limit: String(limit) },
    signal,
  });
}

export async function getNetworkConnection(
  id: string,
  signal?: AbortSignal,
): Promise<NetworkConnection> {
  return apiClient.get<NetworkConnection>(`${ROOT}/${encodeURIComponent(id)}`, { signal });
}

export async function createNetworkConnection(input: {
  name: string;
  scope: NetworkConnectionScope;
}): Promise<NetworkConnection> {
  return apiClient.post<NetworkConnection>(ROOT, input);
}

/** Explicitly starts the enrollment process for one connection. */
export async function connectNetworkConnection(id: string): Promise<NetworkConnection> {
  return apiClient.post<NetworkConnection>(`${ROOT}/${encodeURIComponent(id)}/connect`);
}

/** Fetch only after Connect; callers must keep the URL in transient local state. */
export async function getNetworkEnrollment(
  id: string,
  signal?: AbortSignal,
): Promise<NetworkEnrollment> {
  return apiClient.get<NetworkEnrollment>(`${ROOT}/${encodeURIComponent(id)}/enrollment`, {
    signal,
  });
}

export async function listNetworkPeers(id: string, signal?: AbortSignal): Promise<NetworkPeerList> {
  return apiClient.get<NetworkPeerList>(`${ROOT}/${encodeURIComponent(id)}/peers`, { signal });
}

/** Queues a bounded status refresh; it does not start a connector runtime. */
export async function refreshNetworkConnection(id: string): Promise<NetworkConnection> {
  return apiClient.post<NetworkConnection>(`${ROOT}/${encodeURIComponent(id)}/refresh`);
}

export async function pauseNetworkConnection(id: string): Promise<NetworkConnection> {
  return apiClient.post<NetworkConnection>(`${ROOT}/${encodeURIComponent(id)}/pause`);
}

export async function revokeNetworkConnection(id: string): Promise<NetworkConnection> {
  return apiClient.post<NetworkConnection>(`${ROOT}/${encodeURIComponent(id)}/revoke`);
}

/** Targets shared with the caller, for the workflow step picker (#485). */
export async function listSharedNetworkTargets(signal?: AbortSignal): Promise<NetworkTargetList> {
  return apiClient.get<NetworkTargetList>("/network-targets", {
    params: { skip: "0", limit: "100" },
    signal,
  });
}

/** One organization connection's targets, as far as the caller reaches. */
export async function listConnectionNetworkTargets(
  connectionId: string,
  signal?: AbortSignal,
): Promise<NetworkTargetList> {
  return apiClient.get<NetworkTargetList>(`${ROOT}/${encodeURIComponent(connectionId)}/targets`, {
    params: { skip: "0", limit: "100" },
    signal,
  });
}

export async function createNetworkTarget(
  connectionId: string,
  input: NetworkTargetCreateInput,
): Promise<NetworkTarget> {
  return apiClient.post<NetworkTarget>(
    `${ROOT}/${encodeURIComponent(connectionId)}/targets`,
    input,
  );
}

export async function deleteNetworkTarget(connectionId: string, targetId: string): Promise<void> {
  return apiClient.delete<void>(
    `${ROOT}/${encodeURIComponent(connectionId)}/targets/${encodeURIComponent(targetId)}`,
  );
}

/** Any HTTP status counts as reachable; an unreachable service answers false. */
export async function probeNetworkTarget(targetId: string): Promise<NetworkTargetProbe> {
  return apiClient.post<NetworkTargetProbe>(
    `/network-targets/${encodeURIComponent(targetId)}/probe`,
  );
}
