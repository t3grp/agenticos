import { createServer, type IncomingMessage, type ServerResponse } from "node:http";

/**
 * A synthetic Composio double, for the personal Gmail and Outlook journey (#352).
 *
 * The backend reaches it over loopback through `COMPOSIO_BASE_URL`, the one
 * non-Composio origin that setting accepts, so the spec exercises the real
 * `/me/app-connections` routes, the sealed consent attempt, callback
 * verification, refresh, reconnect and disconnect against accounts that exist
 * only here. No live grant is created and no message is read or sent: this
 * server knows account lifecycle states, never mailbox content.
 *
 * What it deliberately does not do:
 *
 * - **Prove a mailbox identity.** The `displayName` it returns is a synthetic
 *   label saying so. The product displays provider `state.val.displayName`,
 *   which is not a verified email, and this double cannot make it one.
 * - **Serve tool execution.** There is no session or MCP endpoint here, so a
 *   read-only smoke can check authorization and the reviewed catalog actions,
 *   never a fetched message.
 * - **Authenticate the project key.** It requires the header to be present;
 *   whether a real key is accepted is Composio's business.
 *
 * Consent itself happens in the browser: `link` answers with the real
 * `connect.composio.dev` host the backend validates, and the spec intercepts
 * that navigation and renders approve/deny links back to the callback URL this
 * server was handed. The outcome rides in the single-use `session_uri` the
 * callback carries, which is where the real provider reports it too: approval
 * activates the account, denial fails it, and the `status` query parameter the
 * spec forges on both returns is ignored by the product either way.
 */

/** Deliberately not 3000, 8000 or the stub model's 4010. */
const PORT = Number(process.env.E2E_STUB_COMPOSIO_PORT ?? 4011);

/** The auth configs the e2e backend is configured with, and their toolkits. */
const TOOLKIT_BY_AUTH_CONFIG: Record<string, string> = {
  ac_e2e_gmail: "gmail",
  ac_e2e_outlook: "outlook",
};

interface SyntheticAccount {
  id: string;
  userId: string;
  toolkit: string;
  authConfigId: string;
  status: "INITIATED" | "ACTIVE" | "FAILED" | "REVOKED";
  displayName: string;
  sessionConsumed: boolean;
}

const accounts = new Map<string, SyntheticAccount>();
let sequence = 0;

function send(response: ServerResponse, status: number, body: unknown): void {
  response.writeHead(status, { "content-type": "application/json" });
  response.end(JSON.stringify(body));
}

async function readJson(request: IncomingMessage): Promise<Record<string, unknown>> {
  const chunks: Buffer[] = [];
  for await (const chunk of request) chunks.push(chunk as Buffer);
  if (!chunks.length) return {};
  try {
    const parsed: unknown = JSON.parse(Buffer.concat(chunks).toString("utf8"));
    return typeof parsed === "object" && parsed !== null
      ? (parsed as Record<string, unknown>)
      : {};
  } catch {
    return {};
  }
}

function accountView(account: SyntheticAccount) {
  return {
    id: account.id,
    user_id: account.userId,
    toolkit: { slug: account.toolkit },
    auth_config: { id: account.authConfigId, is_disabled: false },
    status: account.status,
    is_disabled: false,
    state: { val: { displayName: account.displayName } },
  };
}

const server = createServer(async (request, response) => {
  const url = new URL(request.url ?? "/", "http://127.0.0.1");
  const path = url.pathname;

  if (path === "/health") return send(response, 200, { ok: true });

  // The spec's one out-of-band lever: a grant revoked at the provider while
  // T3OS still holds the account. Everything after it — refresh reporting
  // reconnect-required, reconnect, disconnect — is the product's own work.
  const revoke = path.match(/^\/__synthetic\/revoke\/(gmail|outlook)$/);
  if (request.method === "POST" && revoke) {
    const active = [...accounts.values()]
      .filter((account) => account.toolkit === revoke[1] && account.status === "ACTIVE")
      .at(-1);
    if (!active) return send(response, 404, { detail: "no active synthetic account" });
    active.status = "REVOKED";
    return send(response, 200, { revoked: active.id });
  }

  if (!path.startsWith("/api/v3.1/")) return send(response, 404, { detail: "not found" });
  if (!request.headers["x-api-key"]) return send(response, 401, { detail: "missing key" });

  if (request.method === "POST" && path === "/api/v3.1/connected_accounts/link") {
    const body = await readJson(request);
    const authConfigId = String(body.auth_config_id ?? "");
    const toolkit = TOOLKIT_BY_AUTH_CONFIG[authConfigId];
    const callbackUrl = String(body.callback_url ?? "");
    if (!toolkit || !callbackUrl) return send(response, 400, { detail: "unknown auth config" });
    sequence += 1;
    const account: SyntheticAccount = {
      id: `ca_e2e_${toolkit}_${sequence}`,
      userId: String(body.user_id ?? ""),
      toolkit,
      authConfigId,
      status: "INITIATED",
      // A label, not an address: the journey asserts it is shown as the
      // provider's display name and never as a verified mailbox.
      displayName: `Synthetic ${toolkit} account ${sequence} (not a verified email)`,
      sessionConsumed: false,
    };
    accounts.set(account.id, account);
    const redirect = new URL(`https://connect.composio.dev/synthetic/${account.id}`);
    redirect.searchParams.set("callback", callbackUrl);
    return send(response, 201, {
      connected_account_id: account.id,
      redirect_url: redirect.href,
      expires_at: new Date(Date.now() + 10 * 60_000).toISOString(),
    });
  }

  if (request.method === "POST" && path === "/api/v3.1/connected_accounts/complete_auth") {
    const body = await readJson(request);
    const session = String(body.session_uri ?? "");
    const match = session.match(/^synthetic-(approve|deny)-(ca_e2e_[a-z]+_\d+)$/);
    const account = match ? accounts.get(match[2]!) : undefined;
    if (!match || !account || account.sessionConsumed || account.userId !== body.user_id) {
      return send(response, 400, { detail: "identity session did not match" });
    }
    account.sessionConsumed = true;
    account.status = match[1] === "approve" ? "ACTIVE" : "FAILED";
    return send(response, 200, {
      connected_account_id: account.id,
      toolkit_slug: account.toolkit,
    });
  }

  if (request.method === "GET" && path === "/api/v3.1/connected_accounts") {
    const wanted = (name: string) => url.searchParams.get(name);
    const items = [...accounts.values()].filter(
      (account) =>
        (!wanted("user_ids") || account.userId === wanted("user_ids")) &&
        (!wanted("toolkit_slugs") || account.toolkit === wanted("toolkit_slugs")) &&
        (!wanted("auth_config_ids") || account.authConfigId === wanted("auth_config_ids")) &&
        (!wanted("connected_account_ids") || account.id === wanted("connected_account_ids")),
    );
    return send(response, 200, { items: items.map(accountView) });
  }

  const remove = path.match(/^\/api\/v3\.1\/connected_accounts\/(ca_e2e_[a-z]+_\d+)$/);
  if (request.method === "DELETE" && remove) {
    if (!accounts.delete(remove[1]!)) return send(response, 404, { detail: "not found" });
    return send(response, 200, {});
  }

  return send(response, 404, { detail: "not found" });
});

server.listen(PORT, "127.0.0.1", () => {
  console.log(`stub composio server listening on 127.0.0.1:${PORT}`);
});
