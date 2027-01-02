import { describe, expect, test } from "bun:test";

import {
  authorizeOperation,
  canonicalJson,
  egressAllowlist,
  egressAllowed,
  payloadDigest,
  verifyToken,
  workspaceName,
  workspacePath,
  type WorkspaceClaims,
} from "./policy";

const SECRET = "test-secret-not-a-real-one";

async function mint(claims: Record<string, unknown>, secret = SECRET): Promise<string> {
  const payload = Buffer.from(JSON.stringify(claims)).toString("base64url");
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const signature = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(payload));
  return `${payload}.${Buffer.from(signature).toString("base64url")}`;
}

const CLAIMS = {
  org: "org-1",
  agent: "agent-1",
  thread: "thread-1",
  level: "write",
  exp: 2000,
  op: "exec",
  digest: "abc123",
  egress: ["example.com"],
  jti: "run-1",
};

describe("verifyToken", () => {
  test("accepts a token T3OS minted", async () => {
    expect(await verifyToken(await mint(CLAIMS), SECRET, 1000)).toEqual(CLAIMS);
  });

  test("refuses a wrong secret, an expired token and a tampered payload", async () => {
    expect(await verifyToken(await mint(CLAIMS, "other"), SECRET, 1000)).toBeNull();
    expect(await verifyToken(await mint(CLAIMS), SECRET, 2000)).toBeNull();
    const token = await mint(CLAIMS);
    const forged = `${Buffer.from(JSON.stringify({ ...CLAIMS, org: "org-2" })).toString("base64url")}.${token.split(".")[1]}`;
    expect(await verifyToken(forged, SECRET, 1000)).toBeNull();
  });

  test("refuses malformed tokens and claims", async () => {
    expect(await verifyToken("", SECRET, 1000)).toBeNull();
    expect(await verifyToken("a.b.c", SECRET, 1000)).toBeNull();
    expect(await verifyToken(await mint({ ...CLAIMS, level: "admin" }), SECRET, 1000)).toBeNull();
    expect(await verifyToken(await mint(CLAIMS), "", 1000)).toBeNull();
  });
});

describe("workspace identity and paths", () => {
  test("one workspace per organization and thread", () => {
    expect(workspaceName(CLAIMS as never)).toBe("org-1:thread-1");
  });

  test("paths sit under /workspace with no parent segments", () => {
    expect(workspacePath("/workspace")).toBe("/workspace");
    expect(workspacePath("/workspace/a/b.csv")).toBe("/workspace/a/b.csv");
    expect(workspacePath("/etc/passwd")).toBeNull();
    expect(workspacePath("/workspace/../secret")).toBeNull();
    expect(workspacePath("/workspace2/x")).toBeNull();
    expect(workspacePath(42)).toBeNull();
  });
});

describe("egress", () => {
  test("default-deny: absent or empty allowlist allows nothing", () => {
    expect(egressAllowlist(undefined)).toEqual([]);
    expect(egressAllowlist([])).toEqual([]);
    expect(egressAllowed("https://example.com/", [])).toBe(false);
  });

  test("only allowlisted HTTPS hosts pass", () => {
    expect(egressAllowlist(["Example.COM", "example.com"])).toEqual(["example.com"]);
    expect(egressAllowed("https://example.com/x", ["example.com"])).toBe(true);
    expect(egressAllowed("http://example.com/x", ["example.com"])).toBe(false);
    expect(egressAllowed("https://sub.example.com/x", ["example.com"])).toBe(false);
    expect(egressAllowed("not a url", ["example.com"])).toBe(false);
  });

  test("malformed allowlists are refused, not trimmed into shape", () => {
    expect(egressAllowlist("example.com")).toBeNull();
    expect(egressAllowlist(["https://example.com"])).toBeNull();
    expect(egressAllowlist([42])).toBeNull();
  });
});

describe("authorizeOperation - the sidecar boundary controls", () => {
  const claims = CLAIMS as unknown as WorkspaceClaims;

  test("the exact approved call passes", () => {
    expect(authorizeOperation(claims, "exec", "abc123", ["example.com"])).toBeNull();
  });

  test("wrong operation is refused", () => {
    expect(authorizeOperation(claims, "write_file", "abc123", null)).toContain("operation");
    expect(authorizeOperation(claims, "destroy", "abc123", null)).toContain("operation");
  });

  test("mismatched payload digest is refused", () => {
    expect(authorizeOperation(claims, "exec", "different", ["example.com"])).toContain("payload");
  });

  test("mismatched approved egress is refused", () => {
    expect(authorizeOperation(claims, "exec", "abc123", ["evil.example"])).toContain("egress");
    expect(authorizeOperation(claims, "exec", "abc123", [])).toContain("egress");
  });

  test("exec without a run id is refused (nothing to spend once)", () => {
    const noRun = { ...claims, jti: undefined };
    expect(authorizeOperation(noRun, "exec", "abc123", ["example.com"])).toContain("run id");
  });

  test("ordinary write never confers destroy; operator does", () => {
    const destroy = { ...claims, op: "destroy" };
    expect(authorizeOperation(destroy, "destroy", "abc123", null)).toContain("operator");
    const operator = { ...destroy, level: "operator" as const };
    expect(authorizeOperation(operator, "destroy", "abc123", null)).toBeNull();
  });

  test("read tokens read and cannot write", () => {
    const read = { ...claims, level: "read" as const, op: "read_file" };
    expect(authorizeOperation(read, "read_file", "abc123", null)).toBeNull();
    const write = { ...read, op: "write_file" };
    expect(authorizeOperation(write, "write_file", "abc123", null)).toContain("read-only");
  });

  test("distinct threads are distinct workspaces", () => {
    const other = { ...claims, thread: "thread-2" };
    expect(workspaceName(other)).not.toBe(workspaceName(claims));
  });
});

describe("payloadDigest", () => {
  test("canonical form ignores key order and matches the T3OS spelling", async () => {
    expect(canonicalJson({ b: 1, a: [true, null] })).toBe('{"a":[true,null],"b":1}');
    const one = await payloadDigest("exec", { source: "s", input: { n: 21 } });
    const two = await payloadDigest("exec", { input: { n: 21 }, source: "s" });
    expect(one).toBe(two);
    expect(one).toMatch(/^[0-9a-f]{64}$/);
  });
});
