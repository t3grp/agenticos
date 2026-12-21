import { expect, test } from "./fixtures";

import { AUTH_STATE } from "./helpers";

test.use({ storageState: AUTH_STATE });

/**
 * Pinning a sidebar entry, end to end: pin from More, reload, still pinned, unpin.
 *
 * The reload is the point. Pins live on the server per user and organization, so
 * a page that kept them only in memory or in the browser would pass every unit
 * test and lose them here. The spec starts by clearing its own pin, because the
 * database outlives a run.
 */
test.describe("Sidebar pins", () => {
  test("pins from More, keeps the pin across a reload, then unpins", async ({ page }, testInfo) => {
    await page.goto("/dashboard");
    let sidebar = page.getByRole("navigation", { name: "Primary" });
    const more = page.getByRole("dialog", { name: "More" });
    const openMore = async () => {
      await sidebar.getByRole("button", { name: /^More\b/ }).click();
      await expect(more).toBeVisible();
    };
    const closeMore = async () => {
      await page.keyboard.press("Escape");
      await expect(more).toBeHidden();
    };
    const pin = () => more.getByRole("button", { name: /^(Pin|Unpin) Skills$/ });

    await openMore();
    // The pin buttons stay disabled until the saved pins have loaded; read
    // the state only once it is the saved state, not the pre-load placeholder
    // (which reports every entry unpinned).
    await expect(pin()).toBeEnabled();
    if ((await pin().getAttribute("aria-pressed")) === "true") await pin().click();
    await closeMore();
    await expect(sidebar.getByRole("link", { name: "Skills" })).toHaveCount(0);
    // The other Knowledge entries stay pinned: since configurable pins landed,
    // a fresh reader has every entry pinned, so unpinning Skills alone leaves
    // the section — and its heading — in place. (The heading going away with
    // its last pin is covered by the nav-pins unit tests.)
    await expect(sidebar.getByRole("heading", { name: "Knowledge" })).toHaveCount(1);
    await page.screenshot({ path: testInfo.outputPath("sidebar-pins-desktop-before.png") });

    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload();
    await page.getByRole("button", { name: "Toggle menu", exact: true }).click();
    await expect(sidebar).toBeVisible();
    // The phone drawer opens in Chat mode; pins live in Developer mode.
    const developer = page.getByRole("button", { name: "Developer", exact: true });
    if (await developer.isVisible()) await developer.click();
    await page.screenshot({ path: testInfo.outputPath("sidebar-pins-mobile-before.png") });

    // Pinning does not navigate and does not close the panel.
    await openMore();
    await expect(more).toBeInViewport({ ratio: 1 });
    await more.getByRole("button", { name: "Pin Skills" }).click();
    await expect(pin()).toHaveAttribute("aria-pressed", "true");
    await expect(more).toBeVisible();
    await expect(page).toHaveURL(/\/dashboard$/);
    await closeMore();
    await expect(sidebar.getByRole("link", { name: "Skills" })).toBeVisible();
    await expect(sidebar.getByRole("heading", { name: "Knowledge" })).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath("sidebar-pins-mobile-after.png") });

    await page.keyboard.press("Escape");
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.reload();
    sidebar = page.getByRole("navigation", { name: "Primary" });
    await expect(sidebar.getByRole("link", { name: "Skills" })).toBeVisible();
    await expect(sidebar.getByRole("heading", { name: "Knowledge" })).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath("sidebar-pins-desktop-after.png") });

    await openMore();
    await more.getByRole("button", { name: "Unpin Skills" }).click();
    await closeMore();
    await expect(sidebar.getByRole("link", { name: "Skills" })).toHaveCount(0);
    // As in the cleanup: the other Knowledge entries stay pinned, so the
    // heading remains.
    await expect(sidebar.getByRole("heading", { name: "Knowledge" })).toHaveCount(1);

    await page.reload();
    await expect(sidebar.getByRole("link", { name: "Chat" })).toBeVisible();
    await expect(sidebar.getByRole("link", { name: "Skills" })).toHaveCount(0);
  });
});
