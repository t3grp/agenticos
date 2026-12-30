import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { LegalPage } from "./legal-page";

vi.mock("next-intl/server", () => ({
  getTranslations: async () => (key: string, values?: { date?: string }) =>
    values?.date ? `${key}:${values.date}` : key,
}));
vi.mock("@/lib/branding-server", () => ({
  readBranding: async () => ({ appName: "AgenticOS" }),
}));
vi.mock("@/components/branding/brand-mark", () => ({
  BrandMark: () => null,
}));

describe("LegalPage", () => {
  it("leaves the article language unset for the English policy text", async () => {
    render(
      await LegalPage({
        title: "Terms",
        lastUpdated: "2026-05-08",
        locale: "en",
        children: <p>Policy prose</p>,
      }),
    );

    expect(screen.getByRole("article")).not.toHaveAttribute("lang");
  });
});
