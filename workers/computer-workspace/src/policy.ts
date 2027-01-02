// Pure policy for the computer-workspace sidecar: token verification,
// path rules and the egress allowlist. Kept free of Cloudflare imports so
// it unit-tests under bun/node without a Worker runtime; `index.ts` wires
// it to the Durable Object and the gateway entrypoint.

export interface WorkspaceClaims {
  org: string;
  agent: string;
  thread: string;
  level: "read" | "write" | "operator";
  exp: number;
  /** The one operation this token authorizes. */
  op: string;
  /** SHA-256 of the canonical payload for that operation. */
  digest: string;
  /** Exec only: the approved egress allowlist, enforced at the gateway. */
  egress?: string[];
  /** Exec only: the approved run's unique id; the DO refuses a replay. */
  jti?: string;
}

const HOST = /^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$/;

function base64UrlDecode(value: string): Uint8Array {
  const padded = value.replace(/-/g, "+").replace(/_/g, "/");
  const binary = atob(padded + "=".repeat((4 - (padded.length % 4)) % 4));
  return Uint8Array.from(binary, (char) => char.charCodeAt(0));
}

function timingSafeEqual(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
  return diff === 0;
}

/**
 * Verify a T3OS-minted token: `base64url(claims).base64url(hmac-sha256)`.
 * The claims are the scope - organization, agent, thread, level - and the
 * workspace is derived from them, never named by the caller.
 */
export async function verifyToken(
  token: string,
  secret: string,
  nowSeconds: number,
): Promise<WorkspaceClaims | null> {
  const [payload, signature, ...rest] = token.split(".");
  if (!payload || !signature || rest.length > 0 || !secret) return null;
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const expected = new Uint8Array(
    await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(payload)),
  );
  let given: Uint8Array;
  let claims: WorkspaceClaims;
  try {
    given = base64UrlDecode(signature);
    claims = JSON.parse(new TextDecoder().decode(base64UrlDecode(payload))) as WorkspaceClaims;
  } catch {
    return null;
  }
  if (!timingSafeEqual(expected, given)) return null;
  if (
    typeof claims.org !== "string" ||
    typeof claims.agent !== "string" ||
    typeof claims.thread !== "string" ||
    (claims.level !== "read" && claims.level !== "write" && claims.level !== "operator") ||
    typeof claims.op !== "string" ||
    typeof claims.digest !== "string" ||
    typeof claims.exp !== "number" ||
    claims.exp <= nowSeconds
  ) {
    return null;
  }
  return claims;
}

/** The Durable Object name for one (organization, thread) workspace. */
export function workspaceName(claims: WorkspaceClaims): string {
  return `${claims.org}:${claims.thread}`;
}

/** A path the workspace will touch, or null. Everything sits under /workspace. */
export function workspacePath(path: unknown): string | null {
  if (typeof path !== "string") return null;
  if (path !== "/workspace" && !path.startsWith("/workspace/")) return null;
  if (path.split("/").includes("..") || path.includes("\\") || path.includes("\0")) return null;
  return path;
}

/**
 * The per-exec egress allowlist from the request, or null when malformed.
 * Default-deny: an absent or empty list allows no host at all. T3OS has
 * already held the list inside the operator ceiling; the Worker re-checks
 * the shape and enforces it at the gateway, so module code cannot widen it.
 */
export function egressAllowlist(value: unknown): string[] | null {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value)) return null;
  const hosts: string[] = [];
  for (const entry of value) {
    if (typeof entry !== "string") return null;
    const host = entry.trim().toLowerCase();
    if (!HOST.test(host)) return null;
    if (!hosts.includes(host)) hosts.push(host);
  }
  return hosts;
}

/** Whether the gateway may fetch this URL under the allowlist. HTTPS only. */
export function egressAllowed(url: string, allowlist: string[]): boolean {
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return false;
  }
  return parsed.protocol === "https:" && allowlist.includes(parsed.hostname.toLowerCase());
}

/** Canonical JSON: sorted keys, no spaces - the digest both sides sign. */
export function canonicalJson(value: unknown): string {
  if (value === null || typeof value !== "object") return JSON.stringify(value) ?? "null";
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  const entries = Object.entries(value as Record<string, unknown>)
    .filter(([, entry]) => entry !== undefined)
    .sort(([a], [b]) => (a < b ? -1 : 1));
  return `{${entries.map(([key, entry]) => `${JSON.stringify(key)}:${canonicalJson(entry)}`).join(",")}}`;
}

/** SHA-256 hex of one operation's canonical payload. */
export async function payloadDigest(operation: string, args: unknown): Promise<string> {
  const bytes = new TextEncoder().encode(canonicalJson({ op: operation, args }));
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(hash)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

const READ_OPERATIONS = new Set(["ensure", "list_files", "read_file", "usage"]);
const WRITE_OPERATIONS = new Set(["write_file", "exec"]);

/**
 * Whether these claims authorize exactly this call, or the refusal.
 * The token binds the operation, the payload digest and (for exec) the
 * approved egress allowlist and run id, so a token minted for one call
 * cannot be spent on another - approval and the egress ceiling are
 * enforced at this boundary, not only in the T3OS caller. Destroy is
 * operator-only: an ordinary write token never confers it.
 */
export function authorizeOperation(
  claims: WorkspaceClaims,
  operation: string,
  digest: string,
  egress: string[] | null,
): string | null {
  if (claims.op !== operation) return "token was not minted for this operation";
  if (claims.digest !== digest) return "token payload does not match this call";
  if (operation === "destroy") {
    return claims.level === "operator" ? null : "destroy needs an operator token";
  }
  if (READ_OPERATIONS.has(operation)) {
    return claims.level === "read" || claims.level === "write"
      ? null
      : "this token cannot read a workspace";
  }
  if (WRITE_OPERATIONS.has(operation) && claims.level !== "write") {
    return "this token is read-only";
  }
  if (operation === "exec") {
    if (typeof claims.jti !== "string" || claims.jti.length === 0) {
      return "exec token carries no approved run id";
    }
    const approved = egressAllowlist(claims.egress ?? []);
    if (approved === null || canonicalJson(approved) !== canonicalJson(egress ?? [])) {
      return "token egress does not match this call";
    }
  }
  return null;
}
