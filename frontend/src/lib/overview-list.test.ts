import { describe, expect, it } from "vitest";

import type { Overview, OverviewItem } from "./overview-api";
import { linkedChat, needsPerson, overviewMatches, overviewSections } from "./overview-list";

const AGENT = { id: "a1", slug: "finance", name: "Finance Analyst", has_avatar: false };

function item(id: string, over: Partial<OverviewItem> = {}): OverviewItem {
  return {
    conversation_id: id,
    title: id,
    status: "open",
    waiting_for: null,
    is_task: false,
    group_id: null,
    agents: [],
    active_at: "2026-12-20T10:00:00Z",
    ...over,
  };
}

const page: Overview = {
  agent_id: null,
  conversation_id: null,
  captain_enabled: false,
  sorting: "on",
  groups: [
    { id: "g1", name: "Month end", reason: "It closes the books." },
    { id: "g2", name: "Store opening", reason: "Opening day." },
  ],
  items: [
    item("loose", { active_at: "2026-12-24T10:00:00Z", status: "needs_you" }),
    item("done", { group_id: "g1", status: "done", active_at: "2026-12-23T10:00:00Z" }),
    item("old", { group_id: "g1", active_at: "2026-12-01T10:00:00Z" }),
    item("new", { group_id: "g1", active_at: "2026-12-22T10:00:00Z", agents: [AGENT] }),
    item("stopped", { group_id: "g2", status: "stopped", active_at: "2026-12-02T10:00:00Z" }),
    item("gone", { group_id: "deleted" }),
  ],
};

const shape = (grouping: "topic" | "status" | "agent") =>
  overviewSections(page, page.items, grouping).map((section) => [
    section.name ?? section.status ?? section.key,
    section.items.map((entry) => entry.conversation_id),
  ]);

describe("the sections", () => {
  it("puts a topic with something waiting first and what has no topic last", () => {
    expect(shape("topic")).toEqual([
      ["Store opening", ["stopped"]],
      ["Month end", ["new", "old", "done"]],
      ["none", ["loose", "gone"]],
    ]);
  });

  it("orders by status and by agent", () => {
    expect(shape("status").map(([name]) => name)).toEqual(["needs_you", "stopped", "open", "done"]);
    expect(shape("agent").map(([name]) => name)).toEqual(["Finance Analyst", "none"]);
  });

  it("orders topics that wait on nobody by their latest activity", () => {
    const quiet = page.items.filter((entry) => !needsPerson(entry));
    const late = item("late", { group_id: "g2", active_at: "2026-12-25T10:00:00Z" });
    expect(
      overviewSections(page, [...quiet, late], "topic").map((section) => section.name),
    ).toEqual(["Store opening", "Month end", null]);
  });
});

describe("searching", () => {
  const found = (search: string, status: OverviewItem["status"] | "all" = "all") =>
    overviewMatches(page, { search, status }).map((entry) => entry.conversation_id);

  it("matches titles, topics and agents, whatever their case", () => {
    expect(found("STOPPED")).toEqual(["stopped"]);
    expect(found(" month end ")).toEqual(["done", "old", "new"]);
    expect(found("finance")).toEqual(["new"]);
  });

  it("narrows by status, and an untitled chat matches nothing it does not say", () => {
    expect(found("", "done")).toEqual(["done"]);
    expect(
      overviewMatches(
        { ...page, items: [item("x", { title: null })] },
        { search: "x", status: "all" },
      ),
    ).toEqual([]);
  });
});

describe("a link in the chat", () => {
  it("names the chat it opens, and nothing else does", () => {
    const origin = "https://os.example";
    expect(linkedChat("/chat?id=c1", origin)).toBe("c1");
    for (const href of [null, "/chat?agent=a", "/agents", "https://evil.example/chat?id=c1"])
      expect(linkedChat(href, origin)).toBeNull();
  });
});
