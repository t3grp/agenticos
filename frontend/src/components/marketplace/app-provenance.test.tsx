import { render, screen } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import { describe, expect, it, vi } from "vitest";

import messages from "../../../messages/en.json";
import { AppLinkedObjects, AppProvenanceBadge } from "./app-provenance";

const app = {
  package_id: "group.t3.document-extraction",
  package_name: "Document Extraction",
  app_id: "app-1",
  app_title: "Document Extraction",
  resources: [
    { key: "app/main", kind: "app", id: "app-1", name: "Document Extraction" },
    { key: "workflow/extract", kind: "workflow", id: "wf-1", name: "Extract document" },
    { key: "table/documents", kind: "table", id: "tbl-1", name: "Documents" },
  ],
};

vi.mock("@/hooks/use-app-provenance", () => ({
  useAppProvenance: () => ({
    apps: [app],
    byResourceId: new Map(app.resources.map((resource) => [resource.id, app])),
  }),
}));

function renderWithIntl(node: React.ReactNode) {
  return render(
    <NextIntlClientProvider locale="en" messages={messages}>
      {node}
    </NextIntlClientProvider>,
  );
}

describe("app provenance", () => {
  it("badges an automation with the app it supports", () => {
    renderWithIntl(<AppProvenanceBadge resourceId="wf-1" relation="supports" />);
    expect(screen.getByRole("link", { name: /Supports: Document Extraction/ })).toHaveAttribute(
      "href",
      "/apps/app-1",
    );
  });

  it("badges a table with the app that uses it", () => {
    renderWithIntl(<AppProvenanceBadge resourceId="tbl-1" relation="usedBy" />);
    expect(screen.getByRole("link", { name: /Used by Document Extraction/ })).toBeInTheDocument();
  });

  it("lists linked objects on the app page", () => {
    renderWithIntl(<AppLinkedObjects appId="app-1" />);
    expect(screen.getByRole("link", { name: /Automation: Extract document/ })).toHaveAttribute(
      "href",
      "/workflows/wf-1",
    );
    expect(screen.getByRole("link", { name: /Table: Documents/ })).toHaveAttribute(
      "href",
      "/tables/tbl-1",
    );
  });

  it("renders nothing for an object no app owns", () => {
    const { container } = renderWithIntl(
      <AppProvenanceBadge resourceId="other" relation="supports" />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
