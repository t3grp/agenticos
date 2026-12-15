import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { Organization } from "@/types";
import { TableFileLimitsForm } from "./table-file-limits-form";

const setTableFileLimits = vi.fn();

vi.mock("@/hooks", () => ({
  useOrganizations: () => ({ setTableFileLimits }),
}));
vi.mock("sonner", () => ({ toast: { error: vi.fn() } }));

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
    ...overrides,
  } as Organization;
}

beforeEach(() => {
  vi.clearAllMocks();
  setTableFileLimits.mockResolvedValue(org());
});

describe("TableFileLimitsForm", () => {
  it("shows the caps in force and saves them back in bytes, deduped", async () => {
    render(
      <TableFileLimitsForm
        org={org({
          table_file_max_bytes: 5 * 1024 * 1024,
          table_file_max_per_cell: 3,
          table_file_allowed_extensions: ["pdf", "png"],
        })}
      />,
    );

    expect(screen.getByLabelText("Max size (MB)")).toHaveValue(5);
    expect(screen.getByLabelText("Max files per cell")).toHaveValue(3);
    const types = screen.getByLabelText("File types");
    expect(types).toHaveValue("pdf, png");
    await userEvent.clear(types);
    await userEvent.type(types, ".PDF, pdf PNG");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Saved"));
    expect(setTableFileLimits).toHaveBeenCalledWith("org-1", {
      table_file_max_bytes: 5 * 1024 * 1024,
      table_file_max_per_cell: 3,
      table_file_allowed_extensions: ["pdf", "png"],
    });
  });

  it("an empty field removes that cap rather than saving zero", async () => {
    render(<TableFileLimitsForm org={org()} />);

    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(setTableFileLimits).toHaveBeenCalledWith("org-1", {
        table_file_max_bytes: null,
        table_file_max_per_cell: null,
        table_file_allowed_extensions: null,
      }),
    );
  });

  it("says Saving while the write flies, and toasts a refusal", async () => {
    let refuse!: (error: Error) => void;
    setTableFileLimits.mockReturnValue(
      new Promise((_resolve, reject) => {
        refuse = reject;
      }),
    );
    render(<TableFileLimitsForm org={org()} />);

    await userEvent.type(screen.getByLabelText("Max size (MB)"), "2");
    await userEvent.type(screen.getByLabelText("Max files per cell"), "4");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByRole("button", { name: "Saving…" })).toBeDisabled();

    refuse(new Error("too large"));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });
});
