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

  it("allows the help runtime without trusting a third-party script host", () => {
    expect(helpContentSecurityPolicy).toContain("worker-src 'self' blob:");
    expect(helpContentSecurityPolicy).toContain("https://api.github.com");
    expect(helpContentSecurityPolicy).toContain("script-src 'self' 'unsafe-inline'");
    expect(helpContentSecurityPolicy).toContain("connect-src 'self' https://api.github.com");
    expect(helpContentSecurityPolicy).not.toContain("unpkg.com");
    expect(helpContentSecurityPolicy).toContain("font-src 'self' https://fonts.gstatic.com");
    expect(helpContentSecurityPolicy).toContain("frame-ancestors 'none'");
    expect(helpContentSecurityPolicy).not.toContain("'unsafe-eval'");
    expect(helpContentSecurityPolicy).not.toContain("*");
  });
});
