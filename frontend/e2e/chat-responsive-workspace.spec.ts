import { test, expect } from "./fixtures";
import { AUTH_STATE } from "./helpers";

test.use({ storageState: AUTH_STATE });

test("sidebars yield in order before a workspace can cover the conversation", async ({ page }) => {
  await page.setViewportSize({ width: 1600, height: 900 });
  await page.goto("/chat");
  const created = await page.request.post("/api/conversations", {
    data: { title: "Responsive workspace geometry" },
  });
  expect(created.ok()).toBe(true);
  const conversation: unknown = await created.json();
  if (
    !conversation ||
    typeof conversation !== "object" ||
    !("id" in conversation) ||
    typeof conversation.id !== "string"
  )
    throw new Error("Expected a conversation ID");
  const id = conversation.id;
  try {
    const message = await page.request.post(`/api/conversations/${id}/messages`, {
      data: { role: "user", content: "Keep this conversation visible beside its workspace." },
    });
    expect(message.ok()).toBe(true);
    await page.goto(`/chat?id=${id}`);
    await expect(page.getByRole("textbox", { name: /^Message / })).toBeVisible();
    // The fork renders two workspace toggles in the composer's controls when an
    // environment agent is selected (Files + Environments), so the bare
    // [data-chat-files] selector is ambiguous: open the Files panel by name.
    await page.getByRole("button", { name: /^Show the files/ }).click();
    const panel = page.locator("[data-workspace-panel]:visible");
    await expect(panel).toBeVisible();
    const nav = page.locator("[data-app-sidebar]");
    const list = page.locator("[data-conversation-sidebar]:visible");
    // Both sidebars start on rails in chat (the conversation list's folded
    // default is the fork's, kept in the 1.122.0 merge). Widen them where they
    // fit so the resize exercises their automatic collapse and their
    // remembered choices.
    await nav.getByRole("button", { name: "Expand the sidebar", exact: true }).click();
    await expect(nav).not.toHaveAttribute("data-collapsed");
    await page.getByRole("button", { name: "Expand conversations sidebar", exact: true }).click();
    await expect(list).not.toHaveAttribute("data-conversation-sidebar", "collapsed");
    for (const [width, navigationCollapsed, listCollapsed] of [
      [1600, false, false],
      [1340, false, true],
      [1100, true, true],
      [1024, true, true],
      [1600, false, false],
    ] as const) {
      await page.setViewportSize({ width, height: 900 });
      await expect
        .poll(() => nav.getAttribute("data-collapsed"))
        .toBe(navigationCollapsed ? "" : null);
      // The collapsed list is the conversation rail, marked as such.
      if (listCollapsed) {
        await expect(
          page.getByRole("button", { name: "Expand conversations sidebar", exact: true }),
        ).toBeVisible();
        await expect(list).toHaveAttribute("data-conversation-sidebar", "collapsed");
      } else await expect(list).toBeVisible();
      await expect
        .poll(async () => {
          const chat = await page.locator("[data-chat-scroller]").boundingBox();
          const workspace = await panel.boundingBox();
          return chat && workspace && chat.width >= 360 && chat.x + chat.width <= workspace.x + 1;
        })
        .toBe(true);
    }
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(nav).not.toBeVisible();
    await expect(list).toHaveCount(0);
    await expect(panel).toBeVisible();
    await panel.getByRole("button", { name: "Chat · Close workspace", exact: true }).click();
    await expect(page.getByRole("textbox", { name: /^Message / })).toBeVisible();
  } finally {
    const deleted = await page.request.delete(`/api/conversations/${id}`);
    expect(deleted.ok()).toBe(true);
  }
});
