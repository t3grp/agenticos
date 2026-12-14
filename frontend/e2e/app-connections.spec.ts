import type { Page } from "@playwright/test";

import { expect, test } from "./fixtures";
import { AUTH_STATE, confirmItIsYou, json, rowsAt } from "./helpers";

/**
 * Personal Gmail and Outlook connection journeys (#352), seeded and synthetic.
 *
 * The accounts are invented by `e2e/stub-composio-server.ts`, which the
 * backend reaches over loopback through `COMPOSIO_BASE_URL`; everything else
 * is the product: the seeded owner's session, the real `/connectors` route,
 * the real `/me/app-connections` API, the sealed consent attempt and its
 * server-side callback verification. Consent navigation goes to the real
 * `connect.composio.dev` host the backend validates and is intercepted here,
 * so no live grant is created and no message is read or sent.
 *
 * Synthetic coverage is not live-account proof. In particular the identity
 * asserted below is the double's `displayName` label, which says it is not a
 * verified email: the product displays provider `state.val.displayName`, and
 * exact mailbox identity still needs a provider-verified contract.
 *
 * The backend half is configuration, not code the spec can supply:
 *
 * ```bash
 * COMPOSIO_API_KEY=e2e-synthetic-placeholder
 * COMPOSIO_AUTH_CONFIGS={"gmail":"ac_e2e_gmail","outlook":"ac_e2e_outlook"}
 * COMPOSIO_BASE_URL=http://127.0.0.1:4011/api/v3.1
 * # FRONTEND_URL must name this frontend, as in a real deployment.
 * ```
 *
 * CI's e2e job sets exactly that. Without it the catalog reports Gmail and
 * Outlook unconfigured and this spec skips, rather than reddening a suite
 * whose backend was never pointed at the double.
 */

const STUB_COMPOSIO_PORT = Number(process.env.E2E_STUB_COMPOSIO_PORT ?? 4011);
const CONNECTIONS = "/api/me/app-connections";

interface CatalogAction {
  name: string;
  read_only: boolean;
  side_effecting: boolean;
  scopes: string[];
}

interface CatalogApp {
  toolkit: string;
  configured: boolean;
  actions: CatalogAction[];
}

const TOOLKITS = [
  {
    toolkit: "gmail",
    name: "Gmail",
    label: "E2E synthetic Gmail",
    readScopes: ["https://www.googleapis.com/auth/gmail.readonly"],
  },
  {
    toolkit: "outlook",
    name: "Outlook",
    label: "E2E synthetic Outlook",
    readScopes: ["Mail.Read", "Calendars.Read"],
  },
] as const;

/**
 * Render the provider consent page the browser was sent to.
 *
 * Both answers return with `status=success` forged onto the callback: the
 * query string reports an attempt, never a grant, so denial must still fail
 * verification and approval must still be verified by the server.
 */
async function interceptConsent(page: Page): Promise<() => number> {
  let intercepted = 0;
  await page.route("https://connect.composio.dev/**", async (route) => {
    intercepted += 1;
    const url = new URL(route.request().url());
    const account = url.pathname.split("/").at(-1) ?? "";
    const callback = url.searchParams.get("callback") ?? "";
    const answer = (outcome: "approve" | "deny") => {
      const target = new URL(callback);
      target.searchParams.set("connected_account_id", account);
      target.searchParams.set("session_uri", `synthetic-${outcome}-${account}`);
      target.searchParams.set("status", "success");
      return target.href.replaceAll("&", "&amp;");
    };
    await route.fulfill({
      contentType: "text/html",
      body:
        `<!doctype html><title>Synthetic consent</title>` +
        `<h1>Synthetic consent</h1>` +
        `<p>No live account is involved in this authorization.</p>` +
        `<a href="${answer("approve")}">Approve synthetic access</a>` +
        `<a href="${answer("deny")}">Deny synthetic access</a>`,
    });
  });
  return () => intercepted;
}

async function consent(page: Page, outcome: "Approve" | "Deny"): Promise<void> {
  await expect(page.getByRole("heading", { name: "Synthetic consent" })).toBeVisible();
  await page.getByRole("link", { name: `${outcome} synthetic access` }).click();
  await page.waitForURL(/\/connectors(\?|$)/);
}

function accountRow(page: Page, label: string) {
  return page
    .getByRole("region", { name: "Your connected accounts" })
    .locator("li")
    .filter({ hasText: label });
}

test.describe("personal Gmail and Outlook connections (synthetic)", () => {
  test.use({ storageState: AUTH_STATE });

  test("denial, verified callback, revocation, reconnect and disconnect", async ({ page }) => {
    test.setTimeout(120_000);
    await confirmItIsYou(page);

    const catalog = await json<{ apps: CatalogApp[] }>(
      page.request,
      `${CONNECTIONS}/catalog?limit=24`,
    );
    const configured = TOOLKITS.every(
      ({ toolkit }) => catalog.apps.find((app) => app.toolkit === toolkit)?.configured,
    );
    test.skip(!configured, "backend is not pointed at the synthetic Composio double (see header)");

    // The read-only contract, from the real catalog route: every reviewed
    // Gmail and Outlook action reads, none writes, and the scopes asked for
    // are the read scopes. No tool is executed and no message is fetched.
    for (const { toolkit, readScopes } of TOOLKITS) {
      const app = catalog.apps.find((candidate) => candidate.toolkit === toolkit);
      expect(app, `catalog has no ${toolkit} entry`).toBeDefined();
      expect(app!.actions.length, `${toolkit} offers no reviewed actions`).toBeGreaterThan(0);
      for (const action of app!.actions) {
        expect(action.read_only, `${action.name} is not read-only`).toBe(true);
        expect(action.side_effecting, `${action.name} is side-effecting`).toBe(false);
        for (const scope of action.scopes) {
          expect(readScopes, `${action.name} asks for ${scope}`).toContain(scope);
        }
      }
    }

    // A previous run that died mid-journey leaves its synthetic rows behind;
    // they are this spec's to remove, and nobody else's.
    for (const row of await rowsAt(page.request, CONNECTIONS)) {
      if (typeof row.label === "string" && row.label.startsWith("E2E synthetic")) {
        const removed = await page.request.delete(`${CONNECTIONS}/${String(row.id)}`);
        expect(removed.ok(), `removing a leftover synthetic row answered ${removed.status()}`).toBe(
          true,
        );
      }
    }

    const consentPages = await interceptConsent(page);

    for (const { toolkit, name, label } of TOOLKITS) {
      await page.goto(`/connectors?app=${toolkit}`);
      await expect(page.getByRole("heading", { name: "Connect your apps" })).toBeVisible();

      // Denial: consent is refused at the provider, and the forged
      // `status=success` on the return does not turn it into a connection.
      await page.getByRole("button", { name: `Connect ${name}`, exact: true }).click();
      const dialog = page.getByRole("dialog");
      await expect(dialog.getByText(/only uses this connection to find and read/)).toBeVisible();
      await dialog.getByLabel("Account label (optional)").fill(label);
      await dialog.getByRole("button", { name: "Continue to app" }).click();
      await consent(page, "Deny");
      await expect(page.getByText("Authorization is not ready yet")).toBeVisible();
      expect(page.url()).not.toContain("connection_attempt");
      expect(page.url()).not.toContain("session_uri");
      const denied = accountRow(page, label);
      await expect(denied.getByText("Connection failed")).toBeVisible();
      await expect(denied.getByText(/Authorization verified/)).toHaveCount(0);

      // Reconnect from the failed account and approve: the callback is
      // verified server-side against the saved attempt, and the identity
      // shown is the provider's synthetic display label.
      await denied.getByRole("button", { name: "Reconnect", exact: true }).click();
      await page.getByRole("dialog").getByRole("button", { name: "Continue to app" }).click();
      await consent(page, "Approve");
      await expect(page.getByText("Your app authorization was verified.")).toBeVisible();
      const connected = accountRow(page, label);
      await expect(connected.getByText(/not a verified email/)).toBeVisible();
      // The first account for a toolkit is its default, and the status line
      // says so after "Connected" - whether a sibling exists depends on what
      // ran before in the shard, so the suffix is optional here.
      await expect(connected.getByText(/^Connected( · Default account)?$/)).toBeVisible();
      await expect(connected.getByText(/Authorization verified/)).toBeVisible();

      // Read-only smoke: checking access re-verifies the grant with the
      // provider and changes nothing about the account.
      await connected.getByRole("button", { name: "Check access", exact: true }).click();
      await expect(page.getByText("Account status refreshed.")).toBeVisible();
      await expect(connected.getByText(/^Connected( · Default account)?$/)).toBeVisible();

      // Revocation at the provider: the next check reports the grant gone
      // and offers reconnect instead of presenting a working account.
      const revoked = await page.request.post(
        `http://127.0.0.1:${STUB_COMPOSIO_PORT}/__synthetic/revoke/${toolkit}`,
      );
      expect(revoked.ok(), `revoking the synthetic grant answered ${revoked.status()}`).toBe(true);
      await connected.getByRole("button", { name: "Check access", exact: true }).click();
      await expect(connected.getByText("Reconnect required")).toBeVisible();
      await expect(connected.getByText(/Authorization verified/)).toHaveCount(0);
      await expect(connected.getByRole("button", { name: "Reconnect", exact: true })).toBeVisible();

      // Reconnect after revocation verifies a fresh grant on the same row.
      await connected.getByRole("button", { name: "Reconnect", exact: true }).click();
      await page.getByRole("dialog").getByRole("button", { name: "Continue to app" }).click();
      await consent(page, "Approve");
      await expect(page.getByText("Your app authorization was verified.")).toBeVisible();
      await expect(connected.getByText(/^Connected( · Default account)?$/)).toBeVisible();

      // Disconnect removes the account from the product, confirmed through
      // the API rather than only by the row leaving the page.
      await connected.getByRole("button", { name: "Disconnect", exact: true }).click();
      await page
        .getByRole("alertdialog")
        .getByRole("button", { name: "Disconnect", exact: true })
        .click();
      await expect(page.getByText("Account disconnected.")).toBeVisible();
      await expect
        .poll(async () => (await rowsAt(page.request, CONNECTIONS)).map((row) => row.label), {
          message: `the ${toolkit} account was disconnected but is still listed`,
        })
        .not.toContain(label);
    }

    // Deny, approve and reconnect-approve per toolkit, every one of them
    // intercepted: no consent navigation reached the live provider.
    expect(consentPages()).toBe(TOOLKITS.length * 3);
  });
});
