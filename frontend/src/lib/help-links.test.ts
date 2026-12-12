import { describe, expect, it } from "vitest";

import { DOCS_URL, LEARN_URL, reportProblemUrl } from "./help-links";

describe("help links", () => {
  it("points at the published docs site and its Learn track", () => {
    expect(DOCS_URL).toBe("https://os.t3.group/help/");
    expect(LEARN_URL).toBe("https://os.t3.group/help/learn/");
  });

  it("opens the bug-report form with the running version filled in", () => {
    expect(reportProblemUrl("1.52.0")).toBe(
      "https://github.com/t3grp/agenticos/issues/new?template=bug_report.yml&version=v1.52.0",
    );
  });
});
