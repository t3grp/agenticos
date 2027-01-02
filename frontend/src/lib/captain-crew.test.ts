import { describe, expect, it } from "vitest";

import type { Overview, OverviewItem } from "@/lib/overview-api";

import { crewBucket, crewDigest, crewMatches, crewSections } from "./captain-crew";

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

const OVERVIEW: Overview = {
  captain_enabled: true,
  agent_id: "a1",
  conversation_id: "home",
  sorting: "on",
  groups: [{ id: "g1", name: "Month end", reason: "It closes the books." }],
  items: [
    item("done-old", { status: "done", active_at: "2026-12-20T08:00:00Z" }),
    item("working", { status: "working", group_id: "g1" }),
    item("needs", { status: "needs_you", waiting_for: "approval" }),
    item("stopped", { status: "stopped", active_at: "2026-12-20T11:00:00Z" }),
    item("open", { agents: [{ id: "a2", name: "Finance Analyst" } as OverviewItem["agents"][0]] }),
  ],
};

describe("crewBucket", () => {
  it("puts waiting and stopped work first, finished last, the rest in hand", () => {
    expect(crewBucket(item("a", { status: "needs_you" }))).toBe("needs");
    expect(crewBucket(item("b", { status: "stopped" }))).toBe("needs");
    expect(crewBucket(item("c", { status: "working" }))).toBe("working");
    expect(crewBucket(item("d", { status: "open" }))).toBe("working");
    expect(crewBucket(item("e", { status: "done" }))).toBe("done");
  });
});

describe("crewSections", () => {
  it("orders Needs you, Working, Done, newest first inside a bucket", () => {
    const sections = crewSections(OVERVIEW.items);
    expect(sections.map((section) => section.bucket)).toEqual(["needs", "working", "done"]);
    expect(sections[0]?.items.map((each) => each.conversation_id)).toEqual(["stopped", "needs"]);
  });

  it("leaves an empty bucket out", () => {
    expect(crewSections([item("only", { status: "done" })])).toEqual([
      { bucket: "done", items: [expect.objectContaining({ conversation_id: "only" })] },
    ]);
    expect(crewSections([])).toEqual([]);
  });
});

describe("crewDigest", () => {
  it("counts the tree it heads", () => {
    expect(crewDigest(OVERVIEW)).toEqual({ needs: 2, working: 2, done: 1 });
  });
});

describe("crewMatches", () => {
  it("matches title, topic group and agent, and everything on no words", () => {
    expect(crewMatches(OVERVIEW, "  ")).toHaveLength(5);
    expect(crewMatches(OVERVIEW, "month").map((each) => each.conversation_id)).toEqual(["working"]);
    expect(crewMatches(OVERVIEW, "finance").map((each) => each.conversation_id)).toEqual(["open"]);
    expect(crewMatches(OVERVIEW, "nothing-here")).toEqual([]);
  });
});
