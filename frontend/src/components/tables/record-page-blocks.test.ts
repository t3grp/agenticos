import { describe, expect, it } from "vitest";
import {
  blockKind,
  isEmptyListItem,
  joinBlocks,
  nextListMarker,
  splitBlocks,
} from "./record-page-blocks";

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

  it("CRLF, an unclosed fence, and runs that change kind split cleanly", () => {
    expect(splitBlocks("one\r\n\r\ntwo")).toEqual(["one", "two"]);
    expect(splitBlocks("```\ncode without an end")).toEqual(["```\ncode without an end"]);
    expect(splitBlocks("~~~\ncode\n~~~\nafter")).toEqual(["~~~\ncode\n~~~", "after"]);
    // A fence interrupts a paragraph; a quote and a table each keep their run.
    expect(splitBlocks("text\n```\ncode\n```")).toEqual(["text", "```\ncode\n```"]);
    expect(splitBlocks("> one\n> two\nplain")).toEqual(["> one\n> two", "plain"]);
    expect(splitBlocks("| A |\n| 1 |\nplain")).toEqual(["| A |\n| 1 |", "plain"]);
    expect(splitBlocks("***\n___\n# Head\n## Next")).toEqual(["***", "___", "# Head", "## Next"]);
    expect(splitBlocks("\n\n  \nonly\n\n")).toEqual(["only"]);
  });

  it("a list keeps its indented continuations and stops at plain text", () => {
    expect(splitBlocks("- one\n  wrapped\n- two\nplain")).toEqual([
      "- one\n  wrapped\n- two",
      "plain",
    ]);
    expect(splitBlocks("1) one\n2) two")).toEqual(["1) one\n2) two"]);
    expect(splitBlocks("* one\n+ two")).toEqual(["* one\n+ two"]);
  });

  it("joining drops empty blocks and trailing blank lines", () => {
    expect(joinBlocks(["a\n\n", "  ", "b\n"])).toBe("a\n\nb");
    expect(joinBlocks([])).toBe("");
  });

  it("every block kind is named from its first line", () => {
    expect(blockKind("")).toBe("empty");
    expect(blockKind("  \ntext")).toBe("empty");
    expect(blockKind("```ts\ncode")).toBe("code");
    expect(blockKind("## Head")).toBe("heading");
    expect(blockKind("---")).toBe("divider");
    expect(blockKind("> quote")).toBe("quote");
    expect(blockKind("- item")).toBe("list");
    expect(blockKind("| A |")).toBe("table");
    expect(blockKind("plain")).toBe("text");
  });

  it("markers keep their indent and punctuation", () => {
    expect(nextListMarker("  - [ ] nested")).toBe("  - [ ] ");
    expect(nextListMarker("* star")).toBe("* ");
    expect(nextListMarker("  9) ninth")).toBe("  10) ");
    expect(nextListMarker("> quoted")).toBeNull();
    expect(isEmptyListItem("3. ")).toBe(true);
    expect(isEmptyListItem("- [x] ")).toBe(true);
    expect(isEmptyListItem("plain")).toBe(false);
  });
});
