import { describe, expect, it } from "vitest";

import { levelOptions } from "./grants";

describe("levelOptions for network rows (#485)", () => {
  it.each(["network_connection", "network_target"] as const)(
    "offers use and edit only for %s",
    (resourceType) => {
      expect(
        levelOptions(resourceType, { mayGrantEditData: false }).map((option) => option.value),
      ).toEqual(["use", "edit"]);
    },
  );

  it("keeps a held read level readable so it can be moved down", () => {
    expect(
      levelOptions("network_target", { mayGrantEditData: false, held: "read" }).map(
        (option) => option.value,
      ),
    ).toEqual(["read", "use", "edit"]);
  });
});
