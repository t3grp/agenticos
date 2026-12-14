// @vitest-environment node
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { afterEach, expect, it, vi } from "vitest";

import { GET } from "./route";

vi.mock("node:fs/promises", () => ({ readFile: vi.fn() }));
afterEach(() => vi.resetAllMocks());

it("serves only the fixed help error document with a real, uncached 404", async () => {
  vi.mocked(readFile).mockResolvedValue("<html>Help not found</html>");
  const response = await GET();
  expect(response.status).toBe(404);
  expect(response.headers.get("content-type")).toBe("text/html; charset=utf-8");
  expect(response.headers.get("cache-control")).toBe("no-store");
  expect(response.headers.get("content-security-policy")).toContain("frame-ancestors 'none'");
  expect(await response.text()).toBe("<html>Help not found</html>");
  expect(readFile).toHaveBeenCalledExactlyOnceWith(
    join(process.cwd(), "public/help/404.html"),
    "utf8",
  );
});

it("does not hide a missing release artifact behind a successful response", async () => {
  vi.mocked(readFile).mockRejectedValue(new Error("ENOENT"));
  await expect(GET()).rejects.toThrow("ENOENT");
});
