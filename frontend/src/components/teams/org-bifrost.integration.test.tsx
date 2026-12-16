import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";

import { OrgBifrost } from "./org-bifrost";
import { apiClient } from "@/lib/api-client";
import type { BifrostKeyStatus, Organization } from "@/types";

vi.mock("@/lib/api-client", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api-client")>("@/lib/api-client");
  return { ...actual, apiClient: { get: vi.fn(), patch: vi.fn(), put: vi.fn(), delete: vi.fn() } };
});
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const state = vi.hoisted(() => ({ mayChange: true }));
vi.mock("@/hooks/use-permissions", () => ({
  usePermissions: () => ({ can: (perm: string) => perm === "org:settings" && state.mayChange }),
}));

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

function org(overrides: Partial<Organization> = {}): Organization {
  return {
    id: "org-1",
    name: "Acme",
    slug: "acme",
    avatar_url: null,
    avatar_color: null,
    is_personal: false,
    owner_id: "u1",
    stripe_customer_id: null,
    subscription_tier: "free",
    seats_limit: null,
    monthly_budget_usd: null,
    chat_may_waive_approvals: false,
    public_live_data: false,
    bifrost_model_enabled: true,
    bifrost_key_source: "deployment",
    speech_to_text_provider: null,
    speech_to_text_model: null,
    speech_to_text_secret_id: null,
    speech_to_text_language: null,
    dictation_max_seconds: 300,
    created_at: "2026-08-01T00:00:00Z",
    updated_at: null,
    ...overrides,
  };
}

let status: BifrostKeyStatus;

beforeEach(() => {
  vi.clearAllMocks();
  state.mayChange = true;
  status = { key_source: "deployment", hint: null };
  vi.mocked(apiClient.get).mockImplementation(async (path: string) =>
    path === "/orgs/org-1/bifrost-key" ? status : { items: [org()], total: 1 },
  );
  vi.mocked(apiClient.patch).mockImplementation(async (_path, body) =>
    org(body as Partial<Organization>),
  );
  vi.mocked(apiClient.put).mockImplementation(async () => {
    status = { key_source: "organization", hint: "1234" };
    return status;
  });
  vi.mocked(apiClient.delete).mockImplementation(async () => {
    status = { key_source: "deployment", hint: null };
    return status;
  });
});

/** The managed Bifrost model and this organization's own key (#550). */
describe("the Bifrost model card", () => {
  it("is on by default and says the deployment key is in use", async () => {
    render(<OrgBifrost org={org()} />, { wrapper });

    expect(screen.getByRole("switch", { name: "Bifrost model" })).toBeChecked();
    expect(await screen.findByText(/Using the deployment key/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Remove key" })).toBeNull();
  });

  it("turns the model off with only that field", async () => {
    render(<OrgBifrost org={org()} />, { wrapper });

    await userEvent.click(screen.getByRole("switch"));

    await waitFor(() =>
      expect(apiClient.patch).toHaveBeenCalledWith("/orgs/org-1", {
        bifrost_model_enabled: false,
      }),
    );
    expect(toast.success).toHaveBeenCalledWith("Bifrost model is off");
  });

  it("sets the organization's key and then shows only its hint", async () => {
    render(<OrgBifrost org={org()} />, { wrapper });
    await screen.findByText(/Using the deployment key/);

    await userEvent.type(screen.getByLabelText("Organization Bifrost key"), "org-key-1234");
    await userEvent.click(screen.getByRole("button", { name: "Set key" }));

    await waitFor(() =>
      expect(apiClient.put).toHaveBeenCalledWith("/orgs/org-1/bifrost-key", {
        api_key: "org-key-1234",
      }),
    );
    expect(await screen.findByText("Using this organization's key (ending 1234).")).toBeVisible();
    expect(screen.getByLabelText("Organization Bifrost key")).toHaveValue("");
    expect(toast.success).toHaveBeenCalledWith("Organization Bifrost key saved");
  });

  it("asks before removing the key, and the fallback resumes", async () => {
    status = { key_source: "organization", hint: "1234" };
    render(<OrgBifrost org={org({ bifrost_key_source: "organization" })} />, { wrapper });
    await screen.findByText(/ending 1234/);

    await userEvent.click(screen.getByRole("button", { name: "Remove key" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("revoke it in Bifrost as well");
    expect(apiClient.delete).not.toHaveBeenCalled();
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove key" }));

    await waitFor(() => expect(apiClient.delete).toHaveBeenCalledWith("/orgs/org-1/bifrost-key"));
    expect(await screen.findByText(/Using the deployment key/)).toBeVisible();
    expect(toast.success).toHaveBeenCalledWith("Organization Bifrost key removed");
  });

  it("is not rendered for somebody who may not change organization settings", () => {
    state.mayChange = false;

    render(<OrgBifrost org={org()} />, { wrapper });

    expect(screen.queryByRole("switch")).toBeNull();
  });
});
