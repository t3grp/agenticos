// @vitest-environment node
import { stat } from "node:fs/promises";
import { join } from "node:path";
import { afterEach, expect, it, vi } from "vitest";

import { checkHelpArtifact } from "./help-artifact";
import { readHelpRedirects } from "./help-redirects";

vi.mock("node:fs/promises", () => ({ stat: vi.fn() }));
vi.mock("./help-redirects", () => ({ readHelpRedirects: vi.fn() }));
afterEach(() => vi.resetAllMocks());

it("requires transferred canonical files, error page, legal notices and search", async () => {
  vi.mocked(readHelpRedirects).mockResolvedValue([
    { source: "/help", destination: "/help/index.html", permanent: false },
    { source: "/help/guide", destination: "/help/guide.html", permanent: false },
  ]);
  vi.mocked(stat).mockResolvedValue({ isFile: () => true } as Awaited<ReturnType<typeof stat>>);
  await checkHelpArtifact();
  expect(stat).toHaveBeenCalledTimes(7);
  expect(stat).toHaveBeenCalledWith(expect.stringContaining(join("help", "guide.html")));
  expect(stat).toHaveBeenCalledWith(
    expect.stringContaining(join("help", "assets", "lib", "mermaid-12.1.0.min.js")),
  );
  expect(stat).toHaveBeenCalledWith(
    expect.stringContaining(join("help", "search", "search_index.json")),
  );
});

it("fails when the generated manifest did not arrive", async () => {
  vi.mocked(readHelpRedirects).mockRejectedValue(new Error("ENOENT"));
  await expect(checkHelpArtifact()).rejects.toThrow("ENOENT");
  expect(stat).not.toHaveBeenCalled();
});

it("fails on a missing transferred file", async () => {
  vi.mocked(readHelpRedirects).mockResolvedValue([]);
  vi.mocked(stat).mockRejectedValue(new Error("ENOENT"));
  await expect(checkHelpArtifact()).rejects.toThrow("ENOENT");
});

it("refuses a directory in place of a required public file", async () => {
  vi.mocked(readHelpRedirects).mockResolvedValue([]);
  vi.mocked(stat).mockResolvedValue({ isFile: () => false } as Awaited<ReturnType<typeof stat>>);
  await expect(checkHelpArtifact()).rejects.toThrow("Missing built help file");
});
