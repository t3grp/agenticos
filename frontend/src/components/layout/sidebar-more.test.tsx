import { describe, expect, it } from "vitest";

import { NAV_GROUPS } from "@/lib/nav-sections";
import { hiddenDestinations } from "./sidebar-more";

const all = () => true;

describe("hiddenDestinations", () => {
  it("keeps what is hidden under the sidebar's own headings, in its order", () => {
    const groups = hiddenDestinations(["connectors", "agents", "tables", "workflows"], all);
    expect(groups.map((group) => group.labelKey)).toEqual(["build", "knowledge", "connections"]);
    expect(groups[0]!.items.map((item) => item.labelKey)).toEqual(["agents", "workflows"]);
  });

  it("leaves out a group with nothing hidden, and an entry the person may not open", () => {
    const tables = NAV_GROUPS.flatMap((group) => group.items).find(
      (item) => item.labelKey === "tables",
    )!;
    expect(tables.permission).toBeDefined();
    const groups = hiddenDestinations(
      ["tables", "agents"],
      (permission) => permission !== tables.permission,
    );
    expect(groups.map((group) => group.labelKey)).toEqual(["build"]);
  });

  it("offers nothing when nothing is hidden", () => {
    expect(hiddenDestinations([], all)).toEqual([]);
  });
});
