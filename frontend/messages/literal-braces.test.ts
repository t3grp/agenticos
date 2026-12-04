import {
  parse,
  TYPE,
  type MessageFormatElement,
  type PluralElement,
  type SelectElement,
} from "@formatjs/icu-messageformat-parser";
import { describe, expect, it } from "vitest";

function choiceKey(node: PluralElement | SelectElement): string {
  return JSON.stringify(
    node.type === TYPE.plural
      ? [node.type, node.value, node.pluralType, node.offset]
      : [node.type, node.value],
  );
}

/** Compare rendered literal braces, never the braces that belong to ICU syntax. */
function sameLiteralBraces(source: string, translation: string): boolean {
  const original = parse(source);
  const translated = parse(translation);
  const choices = new Map<string, Set<string>>();
  let hasBraces = false;

  function collect(nodes: readonly MessageFormatElement[]): void {
    for (const node of nodes) {
      if (node.type === TYPE.literal) hasBraces ||= /[{}]/.test(node.value);
      else if (node.type === TYPE.tag) collect(node.children);
      else if (node.type === TYPE.plural || node.type === TYPE.select) {
        const key = choiceKey(node);
        const options = choices.get(key) ?? new Set<string>();
        choices.set(key, options);
        for (const [name, option] of Object.entries(node.options)) {
          options.add(name);
          collect(option.value);
        }
      }
    }
  }
  collect(original);
  collect(translated);
  if (!hasBraces) return true;

  const selected = new Map<string, string>();
  function signature(nodes: readonly MessageFormatElement[]): string {
    return nodes
      .map((node) => {
        if (node.type === TYPE.literal) return node.value.replace(/[^{}]/g, "");
        if (node.type === TYPE.tag) return signature(node.children);
        if (node.type === TYPE.plural || node.type === TYPE.select) {
          const option = selected.get(choiceKey(node)) ?? "other";
          // A locale may add few/many/zero branches. Compare each with the
          // English other branch when English does not name that category.
          const branch = node.options[option] ?? node.options.other;
          if (branch === undefined) throw new Error("An ICU choice must have an other branch");
          return signature(branch.value);
        }
        return "";
      })
      .join("");
  }

  const variants = [...choices];
  function compare(index: number): boolean {
    const choice = variants[index];
    if (choice === undefined) return signature(original) === signature(translated);
    for (const option of choice[1]) {
      selected.set(choice[0], option);
      if (!compare(index + 1)) return false;
    }
    return true;
  }
  return compare(0);
}

describe("literal brace contract", () => {
  it("ignores ICU arguments, select keys and rich-text tags", () => {
    expect(
      sameLiteralBraces(
        "<strong>{kind, select, agent {{name}} other {None}}</strong>",
        "<strong>{kind, select, agent {{name}} other {Немає}}</strong>",
      ),
    ).toBe(true);
  });

  it("preserves escaped template examples inside rich text", () => {
    expect(
      sameLiteralBraces("Use <code>'{{name}}'</code>", "Використовуйте <code>'{{name}}'</code>"),
    ).toBe(true);
    expect(sameLiteralBraces("Write '{{name}}'", "Запишіть '{''{' name'}'")).toBe(false);
  });

  it("uses the English other branch for additional locale plural categories", () => {
    const source = "{count, plural, one {'{row}'} other {'{rows}'}}";
    expect(
      sameLiteralBraces(
        source,
        "{count, plural, one {'{рядок}'} few {'{рядки}'} many {'{рядків}'} other {'{рядка}'}}",
      ),
    ).toBe(true);
    expect(
      sameLiteralBraces(
        source,
        "{count, plural, one {'{рядок}'} few {'{рядки}'} many {'}'рядків'}'} other {'{рядка}'}}",
      ),
    ).toBe(false);
  });

  it("checks select branches separately so one lost brace cannot cancel another", () => {
    expect(
      sameLiteralBraces(
        "{kind, select, first {'{first}'} other {'{other}'}}",
        "{kind, select, first {'{first'} other {'}{other}'}}",
      ),
    ).toBe(false);
  });

  it("rejects braces substituted for typographic quotation marks", () => {
    expect(sameLiteralBraces("Use “{name}”", "Використовуйте '}'{name}'}'")).toBe(false);
  });
});
