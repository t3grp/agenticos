import { afterEach, describe, expect, it, vi } from "vitest";

import * as helpRedirects from "./help-redirects";
import { nextConfig } from "./next.config";
import { helpContentSecurityPolicy } from "./src/lib/help-routing";

it("uses the same public build identity after config reloads in build workers", async () => {
  const buildId = await nextConfig.generateBuildId?.();
  expect(buildId).toBeTruthy();
  expect(buildId).toBe(process.env.NEXT_PUBLIC_APP_BUILD_ID);

  vi.resetModules();
  const reloaded = await import("./next.config");
  expect(await reloaded.nextConfig.generateBuildId?.()).toBe(buildId);
});

describe("email font response headers", () => {
  it("allows cross-origin font loads only on the public email font path", async () => {
    const rules = await nextConfig.headers?.();
    const emailFontRule = rules?.find((rule) => rule.source === "/fonts/email/:path*");

    expect(emailFontRule?.headers).toEqual([{ key: "Access-Control-Allow-Origin", value: "*" }]);
    expect(
      rules
        ?.filter((rule) => rule.source !== "/fonts/email/:path*")
        .flatMap((rule) => rule.headers)
        .some((header) => header.key.toLowerCase() === "access-control-allow-origin"),
    ).toBe(false);
  });
});

describe("bundled help configuration", () => {
  afterEach(() => vi.restoreAllMocks());

  it("adds only published help aliases beside existing app redirects", async () => {
    vi.spyOn(helpRedirects, "readHelpRedirects").mockResolvedValue([
      { source: "/help", destination: "/help/index.html", permanent: false },
    ]);
    const redirects = await nextConfig.redirects?.();
    expect(redirects).toContainEqual({
      source: "/help",
      destination: "/help/index.html",
      permanent: false,
    });
    expect(redirects).toContainEqual({
      source: "/settings/providers",
      destination: "/connectors/vault",
      permanent: false,
    });
    expect(nextConfig.skipTrailingSlashRedirect).toBeUndefined();
  });

  it("limits the Material policy to help without changing application or file framing", async () => {
    const rules = await nextConfig.headers?.();
    expect(rules?.find((rule) => rule.source === "/help/:path*")?.headers).toEqual([
      { key: "Content-Security-Policy", value: helpContentSecurityPolicy },
    ]);
    expect(rules?.find((rule) => rule.source === "/(.*)")?.headers).not.toContainEqual(
      expect.objectContaining({ key: "Content-Security-Policy" }),
    );
    expect(rules?.find((rule) => rule.source === "/api/files/:path*")?.headers).toContainEqual({
      key: "Content-Security-Policy",
      value: "frame-ancestors 'self'",
    });
  });
});
