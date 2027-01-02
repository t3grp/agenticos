// Computer Workspace sidecar: one Durable Object workspace per
// (organization, thread) on Cloudflare Computer, codemode backend only.
//
// T3OS is the only caller. It mints a five-minute HMAC token naming the
// organization, agent, thread and binding level; the workspace is derived
// from those claims, so no caller can name another workspace. Exec runs an
// ECMAScript module in a fresh Dynamic Worker; its network egress goes
// through the gateway below under the per-exec allowlist T3OS approved
// (default: none). The container backend is experimental upstream and
// stays off in the pilot - the flag refuses rather than runs.
//
// Pilot runbook: docs/design/computer-workspace-pilot.md in the T3OS repo.

import { DurableObject, WorkerEntrypoint } from "cloudflare:workers";

import { getWorkspace, withWorkspace } from "@cloudflare/computer";
import { CodemodeBackend } from "@cloudflare/computer/backends/codemode";

import {
  authorizeOperation,
  egressAllowlist,
  egressAllowed,
  payloadDigest,
  verifyToken,
  workspaceName,
  workspacePath,
  type WorkspaceClaims,
} from "./policy";

interface Env {
  WORKSPACE: DurableObjectNamespace<ComputerWorkspace>;
  LOADER: WorkerLoader;
  COMPUTER_WORKSPACE_SHARED_SECRET: string;
  COMPUTER_CONTAINER_ENABLED?: string;
}

interface GatewayProps {
  allowlist: string[];
}

/**
 * The egress gateway one exec runs behind. The allowlist arrives as
 * entrypoint props chosen by the host from the run's metadata - module
 * code never sees or sets it. HTTPS to an allowlisted host, or 403.
 * Redirects are manual so an allowed host cannot bounce a fetch to a
 * host that was never approved.
 */
export class EgressGateway extends WorkerEntrypoint<Env, GatewayProps> {
  override fetch(request: Request): Promise<Response> {
    if (!egressAllowed(request.url, this.ctx.props.allowlist)) {
      return Promise.resolve(
        new Response("egress denied: host is not in this run's allowlist", { status: 403 }),
      );
    }
    return fetch(request, { redirect: "manual" });
  }
}

class UsageStore extends DurableObject<Env> {
  #table(): void {
    this.ctx.storage.sql.exec(
      "CREATE TABLE IF NOT EXISTS pilot_usage (" +
        "id INTEGER PRIMARY KEY CHECK (id = 1), exec_count INTEGER NOT NULL DEFAULT 0, " +
        "bytes_written INTEGER NOT NULL DEFAULT 0, last_exec_at TEXT)",
    );
    this.ctx.storage.sql.exec("INSERT OR IGNORE INTO pilot_usage (id) VALUES (1)");
  }

  async recordExec(): Promise<void> {
    this.#table();
    this.ctx.storage.sql.exec(
      "UPDATE pilot_usage SET exec_count = exec_count + 1, last_exec_at = ? WHERE id = 1",
      new Date().toISOString(),
    );
  }

  async recordWrite(bytes: number): Promise<void> {
    this.#table();
    this.ctx.storage.sql.exec(
      "UPDATE pilot_usage SET bytes_written = bytes_written + ? WHERE id = 1",
      bytes,
    );
  }

  async usage(): Promise<{ exec_count: number; bytes_written: number; last_exec_at: string | null }> {
    this.#table();
    const [row] = this.ctx.storage.sql
      .exec<{ exec_count: number; bytes_written: number; last_exec_at: string | null }>(
        "SELECT exec_count, bytes_written, last_exec_at FROM pilot_usage WHERE id = 1",
      )
      .toArray();
    return row;
  }

  /** Claim an approved exec run id once; a replayed token is refused. */
  async claimExec(jti: string): Promise<boolean> {
    this.ctx.storage.sql.exec(
      "CREATE TABLE IF NOT EXISTS pilot_exec_runs (jti TEXT PRIMARY KEY, claimed_at TEXT NOT NULL)",
    );
    const existing = this.ctx.storage.sql
      .exec<{ jti: string }>("SELECT jti FROM pilot_exec_runs WHERE jti = ?", jti)
      .toArray();
    if (existing.length > 0) return false;
    // Tokens live five minutes; tombstones older than ten can never be
    // replayed against a time-valid token, so prune them here.
    this.ctx.storage.sql.exec(
      "DELETE FROM pilot_exec_runs WHERE claimed_at < ?",
      new Date(Date.now() - 10 * 60 * 1000).toISOString(),
    );
    this.ctx.storage.sql.exec(
      "INSERT INTO pilot_exec_runs (jti, claimed_at) VALUES (?, ?)",
      jti,
      new Date().toISOString(),
    );
    return true;
  }

  /**
   * Exit step: drop the workspace files and counters, but preserve the
   * spent-exec tombstones. A destroy/recreate inside a token's five-minute
   * lifetime must not resurrect a spent approved run: the tombstones are
   * replay state, not disposable user file state. Rows older than the
   * token lifetime are pruned on claim, so this stays bounded.
   */
  async destroyWorkspace(): Promise<void> {
    this.ctx.storage.sql.exec(
      "CREATE TABLE IF NOT EXISTS pilot_exec_runs (jti TEXT PRIMARY KEY, claimed_at TEXT NOT NULL)",
    );
    const spent = this.ctx.storage.sql
      .exec<{ jti: string; claimed_at: string }>("SELECT jti, claimed_at FROM pilot_exec_runs")
      .toArray();
    await this.ctx.storage.deleteAll();
    this.ctx.storage.sql.exec(
      "CREATE TABLE IF NOT EXISTS pilot_exec_runs (jti TEXT PRIMARY KEY, claimed_at TEXT NOT NULL)",
    );
    for (const row of spent) {
      this.ctx.storage.sql.exec(
        "INSERT INTO pilot_exec_runs (jti, claimed_at) VALUES (?, ?)",
        row.jti,
        row.claimed_at,
      );
    }
  }
}

export class ComputerWorkspace extends withWorkspace(UsageStore, (self) => {
  const { ctx, env } = self as unknown as { ctx: DurableObjectState; env: Env };
  return {
    storage: ctx.storage,
    backends: [
      new CodemodeBackend({
        loader: env.LOADER,
        egress: {
          mode: "http-gateway",
          // Per-run gateway: the allowlist T3OS put in the run's metadata
          // (host-set, invisible to module code) becomes the gateway's
          // props. Absent or malformed metadata denies everything.
          gateway: (execution) => {
            const allowlist = egressAllowlist(
              safeJson(execution.metadata.egress_allowlist),
            ) ?? [];
            const exports_ = ctx.exports as unknown as {
              EgressGateway: (options: { props: GatewayProps }) => Fetcher;
            };
            return exports_.EgressGateway({ props: { allowlist } });
          },
        },
      }),
    ],
  };
}) {}

function safeJson(value: string | undefined): unknown {
  if (value === undefined) return undefined;
  try {
    return JSON.parse(value) as unknown;
  } catch {
    return undefined;
  }
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function error(message: string, status: number): Response {
  return json({ error: message }, status);
}

type Workspace = Awaited<ReturnType<typeof getWorkspace>>;

async function openWorkspace(env: Env, claims: WorkspaceClaims): Promise<{
  stub: DurableObjectStub<ComputerWorkspace>;
  ws: Workspace;
}> {
  const stub = env.WORKSPACE.get(env.WORKSPACE.idFromName(workspaceName(claims)));
  const ws = await getWorkspace(stub as unknown as Parameters<typeof getWorkspace>[0]);
  await ws.fs.mkdir("/workspace", { recursive: true });
  return { stub, ws };
}

async function handle(
  env: Env,
  claims: WorkspaceClaims,
  operation: string,
  args: Record<string, unknown>,
): Promise<Response> {
  const allowlist = operation === "exec" ? egressAllowlist(args.egress_allowlist) : null;
  if (operation === "exec" && allowlist === null) {
    return error("egress_allowlist must be bare host names", 400);
  }
  const digest = await payloadDigest(operation, args);
  const refusal = authorizeOperation(claims, operation, digest, allowlist);
  if (refusal !== null) return error(refusal, 403);
  const { stub, ws } = await openWorkspace(env, claims);
  if (operation === "exec" && !(await stub.claimExec(claims.jti as string))) {
    return error("this approved run has already been spent", 409);
  }
  switch (operation) {
    case "ensure":
      return json({ workspace: workspaceName(claims), level: claims.level, backend: "codemode" });
    case "list_files": {
      const path = workspacePath(args.path ?? "/workspace");
      if (path === null) return error("path must sit under /workspace", 400);
      const entries = await ws.fs.readdir(path);
      return json({
        path,
        entries: entries.map((entry) => ({
          name: entry.name,
          kind: entry.isDirectory ? "directory" : "file",
        })),
      });
    }
    case "read_file": {
      const path = workspacePath(args.path);
      if (path === null) return error("path must sit under /workspace", 400);
      try {
        return json({ path, content: await ws.fs.readFile(path, "utf8") });
      } catch (err) {
        if ((err as { code?: string }).code === "ENOENT") return error("no such file", 404);
        throw err;
      }
    }
    case "write_file": {
      const path = workspacePath(args.path);
      if (path === null || path === "/workspace") {
        return error("path must name a file under /workspace", 400);
      }
      if (typeof args.content !== "string") return error("content must be text", 400);
      const parent = path.slice(0, path.lastIndexOf("/"));
      await ws.fs.mkdir(parent, { recursive: true });
      await ws.fs.writeFile(path, args.content);
      const bytes = new TextEncoder().encode(args.content).length;
      await stub.recordWrite(bytes);
      return json({ path, bytes });
    }
    case "exec": {
      if (args.backend !== undefined && args.backend !== "codemode") {
        return env.COMPUTER_CONTAINER_ENABLED === "true"
          ? error("the container backend is not wired in the pilot", 501)
          : error("only the codemode backend runs in the pilot", 403);
      }
      if (typeof args.source !== "string" || args.source.length === 0) {
        return error("source must be a non-empty ECMAScript module", 400);
      }
      const approvedEgress = allowlist ?? [];
      const handle_ = await ws.runtime.exec(args.source, {
        backend: "codemode",
        cwd: "/workspace",
        input: (args.input ?? null) as never,
        encoding: "utf8",
        metadata: { egress_allowlist: JSON.stringify(approvedEgress) },
      });
      const result = await handle_.result();
      await stub.recordExec();
      return json({
        backend: "codemode",
        status: result.status,
        exit_code: result.exitCode,
        stdout: result.stdout,
        stderr: result.stderr,
        value: result.value ?? null,
        egress_allowlist: approvedEgress,
      });
    }
    case "usage":
      return json({ workspace: workspaceName(claims), ...(await stub.usage()) });
    case "destroy":
      await stub.destroyWorkspace();
      return json({ workspace: workspaceName(claims), destroyed: true });
    default:
      return error("unknown operation", 404);
  }
}

const ROUTES: Record<string, string> = {
  "POST /v1/workspace": "ensure",
  "GET /v1/workspace/files": "list_files",
  "GET /v1/workspace/file": "read_file",
  "PUT /v1/workspace/file": "write_file",
  "POST /v1/workspace/exec": "exec",
  "GET /v1/workspace/usage": "usage",
  "DELETE /v1/workspace": "destroy",
};

const MCP_TOOLS = [
  { name: "workspace_list_files", description: "List files in the thread workspace." },
  { name: "workspace_read_file", description: "Read one workspace file." },
  { name: "workspace_write_file", description: "Write one workspace file." },
  { name: "workspace_exec", description: "Run a JavaScript module in the workspace." },
  { name: "workspace_usage", description: "Report workspace usage counters." },
] as const;

const MCP_OPERATIONS: Record<string, string> = {
  workspace_list_files: "list_files",
  workspace_read_file: "read_file",
  workspace_write_file: "write_file",
  workspace_exec: "exec",
  workspace_usage: "usage",
};

async function handleMcp(
  request: Request,
  env: Env,
  claims: WorkspaceClaims,
): Promise<Response> {
  let body: { id?: unknown; method?: string; params?: Record<string, unknown> };
  try {
    body = (await request.json()) as typeof body;
  } catch {
    return error("invalid JSON body", 400);
  }
  const id = body.id ?? null;
  const reply = (result: unknown): Response => json({ jsonrpc: "2.0", id, result });
  switch (body.method) {
    case "initialize":
      return reply({
        protocolVersion: "2025-03-26",
        capabilities: { tools: {} },
        serverInfo: { name: "computer-workspace", version: "0.1.0" },
      });
    case "tools/list":
      return reply({
        tools: MCP_TOOLS.map((tool) => ({
          ...tool,
          inputSchema: { type: "object", properties: {}, additionalProperties: true },
        })),
      });
    case "tools/call": {
      const name = body.params?.name;
      const operation = typeof name === "string" ? MCP_OPERATIONS[name] : undefined;
      if (operation === undefined) return error("unknown tool", 404);
      const args = (body.params?.arguments ?? {}) as Record<string, unknown>;
      // The exec tool names its allowlist like the REST surface does.
      const response = await handle(env, claims, operation, args);
      const text = await response.text();
      return reply({
        content: [{ type: "text", text }],
        isError: response.status !== 200,
      });
    }
    default:
      return json({
        jsonrpc: "2.0",
        id,
        error: { code: -32601, message: "method not found" },
      });
  }
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    if (url.pathname === "/healthz") {
      return json({
        ok: true,
        backend: "codemode",
        container_enabled: env.COMPUTER_CONTAINER_ENABLED === "true",
      });
    }
    const authorization = request.headers.get("authorization") ?? "";
    const token = authorization.startsWith("Bearer ") ? authorization.slice(7) : "";
    const claims = await verifyToken(
      token,
      env.COMPUTER_WORKSPACE_SHARED_SECRET ?? "",
      Math.floor(Date.now() / 1000),
    );
    if (claims === null) return error("unauthorized", 401);
    try {
      if (url.pathname === "/mcp" && request.method === "POST") {
        return await handleMcp(request, env, claims);
      }
      const operation = ROUTES[`${request.method} ${url.pathname}`];
      if (operation === undefined) return error("not found", 404);
      let args: Record<string, unknown> = {};
      if (request.method === "GET") {
        args = { path: url.searchParams.get("path") ?? undefined };
      } else if (request.method !== "DELETE" && operation !== "ensure") {
        args = (await request.json().catch(() => ({}))) as Record<string, unknown>;
      }
      return await handle(env, claims, operation, args);
    } catch (err) {
      return error(err instanceof Error ? err.message : "workspace call failed", 500);
    }
  },
} satisfies ExportedHandler<Env>;
