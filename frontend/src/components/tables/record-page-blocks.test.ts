import { describe, expect, it } from "vitest";
import { isEmptyListItem, joinBlocks, nextListMarker, splitBlocks } from "./record-page-blocks";

describe("record page blocks", () => {
  it("splits a page into the blocks Markdown already implies", () => {
    const page = [
      "# Title",
      "",
      "First paragraph",
      "still the same paragraph",
      "",
      "- one",
      "- [ ] two",
      "",
      "```ts",
      "const a = 1;",
      "",
      "const b = 2;",
      "```",
      "",
      "| A | B |",
      "| --- | --- |",
      "| 1 | 2 |",
      "",
      "> quoted",
      "",
      "---",
      "",
      "Last",
    ].join("\n");
    expect(splitBlocks(page)).toEqual([
      "# Title",
      "First paragraph\nstill the same paragraph",
      "- one\n- [ ] two",
      "```ts\nconst a = 1;\n\nconst b = 2;\n```",
      "| A | B |\n| --- | --- |\n| 1 | 2 |",
      "> quoted",
      "---",
      "Last",
    ]);
    expect(joinBlocks(splitBlocks(page))).toBe(page);
  });

  it("an empty page is one empty block and stores nothing", () => {
    expect(splitBlocks("")).toEqual([""]);
    expect(joinBlocks([""])).toBe("");
    expect(joinBlocks(["a", "", "b"])).toBe("a\n\nb");
  });

  it("a heading under a paragraph is its own block", () => {
    expect(splitBlocks("text\n## Head\nmore")).toEqual(["text", "## Head", "more"]);
  });

  it("list markers continue and empty items are recognised", () => {
    expect(nextListMarker("- [x] done")).toBe("- [ ] ");
    expect(nextListMarker("2. second")).toBe("3. ");
    expect(nextListMarker("plain")).toBeNull();
    expect(isEmptyListItem("- [ ] ")).toBe(true);
    expect(isEmptyListItem("- item")).toBe(false);
  });
});
