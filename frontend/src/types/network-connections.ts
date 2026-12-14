export type NetworkConnectionScope = "user" | "org";
export type NetworkDesiredState = "active" | "paused" | "revoked";
export type NetworkAuthState =
  | "not_connected"
  | "sign_in_required"
  | "approval_required"
  | "authenticated"
  | "expired"
  | "error";
export type NetworkRuntimeState = "stopped" | "starting" | "running" | "unavailable";
export type NetworkCleanupState = "none" | "pending" | "manual" | "complete";

export interface NetworkConnection {
  id: string;
  organization_id: string;
  owner_user_id: string | null;
  scope: NetworkConnectionScope;
  name: string;
  desired_state: NetworkDesiredState;
  auth_state: NetworkAuthState;
  runtime_state: NetworkRuntimeState;
  cleanup_state: NetworkCleanupState;
  tailnet_name: string | null;
  node_id: string | null;
  last_seen_at: string | null;
  last_error_code: string | null;
  created_at: string;
  updated_at: string;
  can_manage: boolean;
  /** Peer snapshot the list read carries; absent on older payloads. */
  peers?: NetworkPeer[];
}

export interface NetworkConnectionList {
  items: NetworkConnection[];
  total: number;
  available: boolean;
}

/** Private, short-lived enrollment data. Keep it in component state only. */
export interface NetworkEnrollment {
  attempt_id: string | null;
  expires_at: string | null;
  login_url: string | null;
}

export interface NetworkPeer {
  id: string;
  hostname: string;
  dns_name: string | null;
  ips: string[];
  online: boolean;
  os: string;
}

export interface NetworkPeerList {
  items: NetworkPeer[];
  observed_at: string | null;
}

export interface NetworkConnectionScopeKey {
  userId: string;
  orgId: string;
}

export type NetworkServiceType = "http" | "https" | "mcp" | "ssh" | "sftp" | "smb" | "tcp";
export type NetworkTargetAction = "probe" | "open" | "request" | "read" | "write" | "exec";

/** Closed action vocabulary per service, mirroring the backend schema (#485). */
export const NETWORK_TARGET_ACTIONS: Record<NetworkServiceType, readonly NetworkTargetAction[]> = {
  http: ["probe", "open", "request", "read", "write"],
  https: ["probe", "open", "request", "read", "write"],
  mcp: ["probe", "open", "request", "read", "write"],
  ssh: ["probe", "open", "exec"],
  sftp: ["probe", "open", "read", "write"],
  smb: ["probe", "open", "read", "write"],
  tcp: ["probe", "open"],
};

/** One shared service on a device of an organization connection (#485). */
export interface NetworkTarget {
  id: string;
  organization_id: string;
  connection_id: string;
  owner_user_id: string | null;
  visibility: "private" | "org";
  peer_id: string;
  hostname: string;
  dns_name: string | null;
  service_type: NetworkServiceType;
  port: number;
  path_prefix: string | null;
  allowed_actions: NetworkTargetAction[];
  label: string;
  can_use: boolean;
  can_manage: boolean;
  created_at: string;
  updated_at: string;
}

export interface NetworkTargetList {
  items: NetworkTarget[];
  total: number;
}

export interface NetworkTargetCreateInput {
  peer_id: string;
  hostname: string;
  dns_name: string | null;
  service_type: NetworkServiceType;
  port: number;
  path_prefix: string | null;
  allowed_actions: NetworkTargetAction[];
  label: string;
}

export interface NetworkTargetProbe {
  reachable: boolean;
  status: number | null;
  truncated: boolean;
}
