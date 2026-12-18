import { fireEvent, render, screen } from "@testing-library/react";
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
    { key: "agent/extractor", kind: "agent", id: "agt-1", name: "Extractor" },
    { key: "skill/extract", kind: "skill", id: "skl-1", name: "Extraction" },
    { key: "other/thing", kind: "other", id: "oth-1", name: "Thing" },
  ],
};

const emptyApp = { ...app, app_id: "app-2", resources: [app.resources[0]] };
const nestedApp = {
  ...app,
  resources: [...app.resources, { key: "app/nested", kind: "app", id: "app-3", name: "Nested" }],
};

vi.mock("@/hooks/use-app-provenance", () => ({
  useAppProvenance: () => ({
    apps: [nestedApp, emptyApp],
    byResourceId: new Map(nestedApp.resources.map((resource) => [resource.id, nestedApp])),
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
    const link = screen.getByRole("link", { name: /Supports: Document Extraction/ });
    expect(link).toHaveAttribute("href", "/apps/app-1");
    fireEvent.click(link);
  });

  it("badges a table with the app that uses it", () => {
    renderWithIntl(<AppProvenanceBadge resourceId="tbl-1" relation="usedBy" />);
    expect(screen.getByRole("link", { name: /Used by Document Extraction/ })).toBeInTheDocument();
  });

  it("lists linked objects on the app page", () => {
    renderWithIntl(<AppLinkedObjects appId="app-1" />);
    expect(screen.getByText("Installed from Document Extraction")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Automation: Extract document/ })).toHaveAttribute(
      "href",
      "/workflows/wf-1",
    );
    expect(screen.getByRole("link", { name: /Table: Documents/ })).toHaveAttribute(
      "href",
      "/tables/tbl-1",
    );
  });

  it("badges an agent as part of the app", () => {
    renderWithIntl(<AppProvenanceBadge resourceId="agt-1" relation="partOf" />);
    expect(screen.getByRole("link", { name: /Part of Document Extraction/ })).toBeInTheDocument();
  });

  it("renders nothing for the app itself", () => {
    const { container } = renderWithIntl(
      <AppProvenanceBadge resourceId="app-1" relation="supports" />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("lists agent, skill and unknown kinds on the app page", () => {
    renderWithIntl(<AppLinkedObjects appId="app-1" />);
    expect(screen.getByRole("link", { name: /Agent: Extractor/ })).toHaveAttribute(
      "href",
      "/agents/agt-1",
    );
    expect(screen.getByRole("link", { name: /Skill: Extraction/ })).toHaveAttribute(
      "href",
      "/skills/skl-1",
    );
    expect(screen.getByRole("link", { name: /App: Thing/ })).toHaveAttribute("href", "#");
  });

  it("still names where the app was installed from with no linked objects", () => {
    renderWithIntl(<AppLinkedObjects appId="app-2" />);
    expect(screen.getByText("Installed from Document Extraction")).toBeInTheDocument();
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("renders nothing for an unknown app", () => {
    const { container } = renderWithIntl(<AppLinkedObjects appId="missing" />);
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing for an object no app owns", () => {
    const { container } = renderWithIntl(
      <AppProvenanceBadge resourceId="other" relation="supports" />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
