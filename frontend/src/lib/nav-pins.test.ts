import { describe, expect, it } from "vitest";

import {
  buildNavLayout,
  defaultPinIds,
  effectivePins,
  isPinnable,
  navItemId,
  storedPins,
  toggledPins,
} from "./nav-pins";
import { NAV_GROUPS, type NavItem } from "./nav-sections";

const allVisible = () => true;
const ids = (items: NavItem[]) => items.map(navItemId);

function layout(overrides: Partial<Parameters<typeof buildNavLayout>[0]> = {}) {
  return buildNavLayout({
    pinnedIds: [],
    pathname: "/settings/profile",
    isVisible: allVisible,
    isAdmin: false,
    ...overrides,
  });
}

describe("buildNavLayout", () => {
  it("shows no pins for an explicitly empty layout", () => {
    const result = layout();
    expect(result.fixed).toEqual([]);
    expect(result.pinned).toEqual([]);
    expect(result.current).toBeNull();
  });

  it("keeps pins in the order they were saved and drops repeats", () => {
    expect(ids(layout({ pinnedIds: ["skills", "agents", "skills"] }).pinned)).toEqual([
      "skills",
      "agents",
    ]);
  });

  it("groups visible pins in More order and keeps pin order within each section", () => {
    const result = layout({ pinnedIds: ["skills", "workflows", "agents", "allApps"] });

    expect(result.sidebarSections.map((section) => section.labelKey)).toEqual([
      "apps",
      "build",
      "knowledge",
    ]);
    expect(result.sidebarSections.map((section) => ids(section.items))).toEqual([
      ["allApps"],
      ["workflows", "agents"],
      ["skills"],
    ]);
  });

  it("removes a section heading when its last pin is removed", () => {
    const withPin = layout({ pinnedIds: ["skills"] });
    expect(withPin.sidebarSections.map((section) => section.labelKey)).toContain("knowledge");

    const withoutPin = layout({ pinnedIds: toggledPins(["skills"], "skills") });
    expect(withoutPin.sidebarSections.map((section) => section.labelKey)).not.toContain(
      "knowledge",
    );
  });

  it("ignores unknown ids and entries the caller may not see", () => {
    const result = layout({
      pinnedIds: ["retired", "chat", "agents", "skills"],
      isVisible: (item) => item.labelKey !== "skills",
    });
    expect(ids(result.pinned)).toEqual(["chat", "agents"]);
  });

  it("does not create headings for stale or hidden pins", () => {
    const result = layout({
      pinnedIds: ["retired", "skills"],
      isVisible: (item) => item.labelKey !== "skills",
    });

    expect(result.sidebarSections).toEqual([]);
  });

  it("hides the admin entry from anyone who is not an admin, and never pins it for them", () => {
    const member = layout({ pinnedIds: ["adminOverview"] });
    expect(member.pinned).toEqual([]);
    expect(member.more.flatMap((section) => ids(section.items))).not.toContain("adminOverview");

    const admin = layout({ isAdmin: true, pinnedIds: ["adminOverview"] });
    expect(ids(admin.pinned)).toEqual(["adminOverview"]);
    expect(admin.more.at(-1)).toMatchObject({ labelKey: null });
    expect(admin.sidebarSections.at(-1)).toMatchObject({ labelKey: null, items: admin.pinned });
  });

  it("groups More as the navigation table does, with no Monitoring group", () => {
    const labels = layout({ isAdmin: true }).more.map((section) => section.labelKey);
    expect(labels).toEqual([
      null,
      "apps",
      "build",
      "projects",
      "knowledge",
      "connections",
      "organization",
      null,
    ]);
  });

  it("leaves out a group with nothing visible", () => {
    const result = layout({ isVisible: (item) => item.labelKey === "agents" });
    expect(result.more.map((section) => section.labelKey)).toEqual(["build"]);
  });

  it("shows the current page when it is neither fixed nor pinned", () => {
    expect(layout({ pathname: "/en/skills/abc" }).current?.labelKey).toBe("skills");
  });

  it("puts the unpinned current page under its section heading and removes it when leaving", () => {
    const onSkills = layout({ pathname: "/skills/abc" });
    expect(onSkills.sidebarSections.map((section) => section.labelKey)).toEqual(["knowledge"]);
    expect(ids(onSkills.sidebarSections[0]!.items)).toEqual(["skills"]);

    const afterLeaving = layout({ pathname: "/settings/profile" });
    expect(afterLeaving.sidebarSections).toEqual([]);
  });

  it("keeps pins and the current page together under one section heading", () => {
    const result = layout({ pinnedIds: ["tables"], pathname: "/skills/abc" });

    expect(result.sidebarSections).toHaveLength(1);
    expect(result.sidebarSections[0]).toMatchObject({ labelKey: "knowledge" });
    expect(ids(result.sidebarSections[0]!.items)).toEqual(["tables", "skills"]);
  });

  it.each([
    ["pinned", "/skills", ["skills"]],
    ["owned by no entry", "/settings/profile", []],
  ])("shows no current page when it is %s", (_name, pathname, pinnedIds) => {
    expect(layout({ pathname, pinnedIds }).current).toBeNull();
  });

  it("shows no current page the caller may not see", () => {
    expect(layout({ pathname: "/skills", isVisible: () => false }).current).toBeNull();
  });
});

describe("toggledPins", () => {
  it("appends an unpinned entry, so pins keep the order they were made in", () => {
    expect(toggledPins(["agents"], "skills")).toEqual(["agents", "skills"]);
  });

  it("removes a pinned entry", () => {
    expect(toggledPins(["agents", "skills"], "agents")).toEqual(["skills"]);
  });

  it("drops saved ids this build no longer knows", () => {
    expect(toggledPins(["retired", "agents"], "skills")).toEqual(["agents", "skills"]);
  });
});

describe("isPinnable", () => {
  it("accepts every navigation entry", () => {
    for (const group of NAV_GROUPS) {
      for (const item of group.items) {
        expect(isPinnable(item.labelKey), item.labelKey).toBe(true);
      }
    }
  });
});

describe("preference versions", () => {
  it("defaults every known item only when no preference exists", () => {
    expect(effectivePins([], false)).toEqual(defaultPinIds());
    expect(effectivePins(storedPins([]), true)).toEqual([]);
  });
  it("resets legacy pin lists to every section", () => {
    expect(effectivePins(["skills"], true)).toEqual(defaultPinIds());
  });
  it("pins entries added since a saved list's format version", () => {
    // Saved before Marketplace existed: it arrives pinned, not buried in More.
    expect(effectivePins(["navPinsFormatV2", "chat", "allApps"], true)).toEqual([
      "chat",
      "allApps",
      "marketplace",
      "today",
      "rooms",
      "overview",
      "captain",
    ]);
    // Captain is the only entry added since the previous version.
    expect(effectivePins(["navPinsFormatV6", "chat"], true)).toEqual(["chat", "captain"]);
    // Unpinning it saves under the current marker and stays unpinned.
    const unpinned = toggledPins(["chat", "allApps", "marketplace"], "marketplace");
    expect(effectivePins(storedPins(unpinned), true)).toEqual(["chat", "allApps"]);
  });
  it("round trips unpin and re-pin, including former fixed items", () => {
    const unpinned = toggledPins(defaultPinIds(), "chat");
    expect(effectivePins(storedPins(unpinned), true)).not.toContain("chat");
    expect(effectivePins(storedPins(toggledPins(unpinned, "chat")), true)).toContain("chat");
  });
});
