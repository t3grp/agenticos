import { describe, expect, it, vi } from "vitest";

import { getLocaleChoice, getLocaleFlag, locales } from "@/i18n";

vi.mock("next-intl/server", () => ({ getRequestConfig: (config: unknown) => config }));

describe("locale flags", () => {
  it("keeps a flag in front of every served language's name", () => {
    for (const locale of locales) {
      expect(getLocaleFlag(locale)).not.toBe("");
      expect(getLocaleChoice(locale).startsWith(`${getLocaleFlag(locale)} `)).toBe(true);
    }
    expect(getLocaleChoice("en")).toBe("🇬🇧 English");
  });
});
