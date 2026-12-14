import { readFile } from "node:fs/promises";
import { afterEach, describe, expect, it, vi } from "vitest";

import { readHelpRedirects } from "./help-redirects";

vi.mock("node:fs/promises", () => {
  const readFile = vi.fn();
  return { readFile, default: { readFile } };
});

afterEach(() => vi.resetAllMocks());

describe("built help aliases", () => {
  it("confines every redirect to help and lets Next preserve query strings", async () => {
    vi.mocked(readFile).mockResolvedValue(
      JSON.stringify({
        "": "index.html",
        channels: "channels.html",
        "channels/index.html": "channels.html",
        about: "about/index.html",
      }),
    );
    expect(await readHelpRedirects()).toEqual([
      { source: "/help", destination: "/help/index.html", permanent: false },
      { source: "/help/channels", destination: "/help/channels.html", permanent: false },
      { source: "/help/channels/index.html", destination: "/help/channels.html", permanent: false },
      { source: "/help/about", destination: "/help/about/index.html", permanent: false },
    ]);
  });

  it.each([
    null,
    [],
    {},
    { "": "index.html", "../api": "channels.html" },
    { "": "index.html", channels: "https://example.com/a.html" },
    { "": "index.html", channels: "../private.html" },
    { "": "index.html", "channels(.*)": "channels.html" },
    { "": "index.html", channels: "channels" },
    { "": "index.html", channels: 1 },
    { "": "index.html", "channels.html": "channels.html" },
  ])("rejects malformed or unsafe build metadata: %j", async (manifest) => {
    vi.mocked(readFile).mockResolvedValue(JSON.stringify(manifest));
    await expect(readHelpRedirects()).rejects.toThrow();
  });

  it("fails instead of silently shipping without the built help", async () => {
    vi.mocked(readFile).mockRejectedValue(new Error("ENOENT"));
    await expect(readHelpRedirects()).rejects.toThrow("ENOENT");
  });
});
