/**
 * The record page as blocks over Markdown storage.
 *
 * A block is a run of lines Markdown already treats as one thing - a fenced
 * code block, a table, a list, a quote, a heading, a divider, or a paragraph.
 * Splitting and joining round-trips the stored text (blank lines between
 * blocks normalise to one), so the page editor can reorder and edit blocks
 * without a second storage format.
 */

const FENCE = /^\s*(```|~~~)/;
const HEADING = /^#{1,6}\s/;
const DIVIDER = /^\s*(-{3,}|\*{3,}|_{3,})\s*$/;
const QUOTE = /^\s*>/;
const LIST_ITEM = /^\s*([-*+]|\d+[.)])\s/;
const TABLE_ROW = /^\s*\|/;

function kindOf(line: string): "heading" | "divider" | "quote" | "list" | "table" | "text" {
  if (HEADING.test(line)) return "heading";
  if (DIVIDER.test(line)) return "divider";
  if (QUOTE.test(line)) return "quote";
  if (LIST_ITEM.test(line)) return "list";
  if (TABLE_ROW.test(line)) return "table";
  return "text";
}

/** Split stored Markdown into blocks. An empty page is one empty block. */
export function splitBlocks(markdown: string): string[] {
  const lines = markdown.replace(/\r\n/g, "\n").split("\n");
  const blocks: string[] = [];
  let index = 0;
  while (index < lines.length) {
    const line = lines[index] ?? "";
    if (!line.trim()) {
      index += 1;
      continue;
    }
    if (FENCE.test(line)) {
      const start = index;
      index += 1;
      while (index < lines.length && !FENCE.test(lines[index] ?? "")) index += 1;
      if (index < lines.length) index += 1;
      blocks.push(lines.slice(start, index).join("\n"));
      continue;
    }
    const kind = kindOf(line);
    if (kind === "heading" || kind === "divider") {
      blocks.push(line);
      index += 1;
      continue;
    }
    const start = index;
    index += 1;
    while (index < lines.length) {
      const next = lines[index] ?? "";
      if (!next.trim() || FENCE.test(next)) break;
      const nextKind = kindOf(next);
      // A list keeps its indented continuation lines; other runs stop where
      // the kind changes so a heading under a paragraph stays its own block.
      const continues =
        kind === "list" ? nextKind === "list" || /^\s{2,}\S/.test(next) : nextKind === kind;
      if (!continues) break;
      index += 1;
    }
    blocks.push(lines.slice(start, index).join("\n"));
  }
  return blocks.length ? blocks : [""];
}

/** Join blocks back to the Markdown that is stored. */
export function joinBlocks(blocks: string[]): string {
  return blocks
    .map((block) => block.replace(/\n+$/, ""))
    .filter((block) => block.trim())
    .join("\n\n");
}

export type BlockKind = ReturnType<typeof kindOf> | "code" | "empty";

/** How a block presents while it is being edited. */
export function blockKind(block: string): BlockKind {
  const first = block.split("\n")[0] ?? "";
  if (!first.trim()) return "empty";
  if (FENCE.test(first)) return "code";
  return kindOf(first);
}

/** The list marker a new line in this block continues with, if any. */
export function nextListMarker(line: string): string | null {
  const todo = /^(\s*[-*+])\s\[[ xX]\]\s/.exec(line);
  if (todo) return `${todo[1]} [ ] `;
  const bullet = /^(\s*[-*+])\s/.exec(line);
  if (bullet) return `${bullet[1]} `;
  const numbered = /^(\s*)(\d+)([.)])\s/.exec(line);
  if (numbered) return `${numbered[1]}${Number(numbered[2]) + 1}${numbered[3]} `;
  return null;
}

/** Whether a list line holds nothing but its marker - Enter then leaves the list. */
export function isEmptyListItem(line: string): boolean {
  return /^\s*([-*+]|\d+[.)])\s(\[[ xX]\]\s)?$/.test(line);
}
