import { describe, expect, it } from "vitest";

import { helpContentSecurityPolicy, isHelpPath } from "./help-routing";

describe("the public help namespace", () => {
  it.each(["/help", "/help/", "/help/channels.html", "/help/search/search_index.json"])(
    "includes %s",
    (path) => expect(isHelpPath(path)).toBe(true),
  );

  it.each(["/helpful", "/help-api", "/api/help", "/orgs", "/pl/help", "/HELP"])(
    "does not exempt %s",
    (path) => expect(isHelpPath(path)).toBe(false),
  );

  it("allows local search, Material initialization and its named CDN dependencies", () => {
    expect(helpContentSecurityPolicy).toContain("worker-src 'self' blob:");
    expect(helpContentSecurityPolicy).toContain("https://api.github.com");
    expect(helpContentSecurityPolicy).toContain(
      "script-src 'self' 'unsafe-inline' https://unpkg.com",
    );
    expect(helpContentSecurityPolicy).toContain("font-src 'self' https://fonts.gstatic.com");
    expect(helpContentSecurityPolicy).toContain("frame-ancestors 'none'");
    expect(helpContentSecurityPolicy).not.toContain("'unsafe-eval'");
    expect(helpContentSecurityPolicy).not.toContain("*");
  });
});
