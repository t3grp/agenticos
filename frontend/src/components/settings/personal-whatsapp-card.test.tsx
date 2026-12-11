import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useAgents } from "@/hooks/use-agents";
import { usePersonalWhatsApp } from "@/hooks/use-personal-whatsapp";
import { getPersonalWhatsAppQr, type PersonalWhatsAppStatus } from "@/lib/personal-whatsapp-api";
import type { Agent } from "@/types/agents";
import { PersonalWhatsAppCard } from "./personal-whatsapp-card";

vi.mock("@/hooks/use-agents", () => ({ useAgents: vi.fn() }));
vi.mock("@/hooks/use-personal-whatsapp", () => ({ usePersonalWhatsApp: vi.fn() }));
vi.mock("@/lib/personal-whatsapp-api", () => ({
  getPersonalWhatsAppQr: vi.fn(),
  PERSONAL_WHATSAPP_CONSENT_VERSION: "personal-whatsapp-v1",
}));

const STATUS: PersonalWhatsAppStatus = {
  available: true,
  state: "unlinked",
  qr_expires_at: null,
  unlink_status: "none",
  manual_removal_required: false,
};

const agent = {
  id: "agent-1",
  name: "Support",
  status: "published",
  can_publish: true,
} as Agent;

function mockHooks(status = STATUS, activeOrgId = "org-1") {
  const personal = {
    activeOrgId,
    status,
    isLoading: false,
    error: null,
    refresh: vi.fn().mockResolvedValue(undefined),
    start: vi.fn().mockResolvedValue({ state: "starting" as const }),
    isStarting: false,
    unlink: vi.fn().mockResolvedValue({
      state: "unlink_pending" as const,
      unlink_status: "pending" as const,
      manual_removal_required: false,
    }),
    isUnlinking: false,
    eraseAfterManualRemoval: vi.fn().mockResolvedValue({
      state: "unlinked" as const,
      unlink_status: "local_erased" as const,
      manual_removal_required: false,
    }),
    isErasing: false,
  };
  vi.mocked(usePersonalWhatsApp).mockReturnValue(
    personal as unknown as ReturnType<typeof usePersonalWhatsApp>,
  );
  vi.mocked(useAgents).mockReturnValue({
    agents: [agent],
    isLoading: false,
  } as unknown as ReturnType<typeof useAgents>);
  return personal;
}

beforeEach(() => {
  vi.clearAllMocks();
  mockHooks();
  vi.mocked(getPersonalWhatsAppQr).mockResolvedValue({
    qr_code: "synthetic-pairing-payload",
    expires_at: new Date(Date.now() + 60_000).toISOString(),
  });
});

afterEach(() => vi.useRealTimers());

describe("personal WhatsApp settings", () => {
  it("requires all warnings and a publishable agent before sending explicit consent", async () => {
    const user = userEvent.setup();
    const personal = mockHooks();
    render(<PersonalWhatsAppCard />);

    const start = screen.getByRole("button", { name: "Continue to pairing" });
    expect(start).toBeDisabled();
    for (const name of [
      "I understand the terms and number-ban risk.",
      "I understand the server will have full access to the linked device.",
      "I understand the connection may stop working without notice.",
    ]) {
      await user.click(screen.getByRole("checkbox", { name }));
    }
    expect(start).toBeDisabled();
    await user.click(screen.getByRole("combobox", { name: "Choose an agent" }));
    await user.click(await screen.findByRole("option", { name: "Support" }));
    expect(start).toBeEnabled();
    await user.click(start);

    expect(personal.start).toHaveBeenCalledWith({
      agent_id: "agent-1",
      consent_version: "personal-whatsapp-v1",
      accepted_warnings: {
        terms_and_number_ban_risk: true,
        full_server_device_access: true,
        unofficial_protocol_breakage: true,
      },
    });
  });

  it("does not offer drafts or agents the caller cannot publish", async () => {
    const user = userEvent.setup();
    mockHooks();
    vi.mocked(useAgents).mockReturnValue({
      agents: [
        { ...agent, status: "draft" },
        { ...agent, id: "agent-2", name: "No publish access", can_publish: false },
      ],
      isLoading: false,
    } as unknown as ReturnType<typeof useAgents>);
    render(<PersonalWhatsAppCard />);
    await user.click(screen.getByRole("combobox", { name: "Choose an agent" }));
    expect(screen.queryByRole("option", { name: "Support" })).not.toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "No publish access" })).not.toBeInTheDocument();
  });

  it("shows unlink pending as disabled cleanup progress", () => {
    mockHooks({ ...STATUS, state: "unlink_pending", unlink_status: "pending" });
    render(<PersonalWhatsAppCard />);
    expect(screen.getByText(/Unlink is pending/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Continue to pairing" })).not.toBeInTheDocument();
  });

  it("requires cleanup after failed pairing before another consent start", async () => {
    const user = userEvent.setup();
    const personal = mockHooks({ ...STATUS, state: "failed" });
    render(<PersonalWhatsAppCard />);

    expect(screen.getByText(/Clean up the failed attempt before trying again/)).toBeVisible();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clean up failed pairing" }));
    await user.click(screen.getByRole("button", { name: "Unlink account" }));
    expect(personal.unlink).toHaveBeenCalledTimes(1);
  });

  it("hides activation while either feature gate is off but keeps unlink available", async () => {
    const user = userEvent.setup();
    const personal = mockHooks({ ...STATUS, available: false, state: "linked" });
    render(<PersonalWhatsAppCard />);

    expect(
      screen.getByText(
        "WhatsApp remains linked, but this feature is disabled. A paused connection may still handle or send a message before it stops.",
      ),
    ).toBeVisible();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Unlink WhatsApp" }));
    await user.click(screen.getByRole("button", { name: "Unlink account" }));
    expect(personal.unlink).toHaveBeenCalledTimes(1);
  });

  it("shows manual removal steps before the user attests to local erasure", async () => {
    const user = userEvent.setup();
    const personal = mockHooks({
      ...STATUS,
      state: "manual_removal_required",
      unlink_status: "manual_removal_required",
      manual_removal_required: true,
    });
    render(<PersonalWhatsAppCard />);
    expect(screen.getByText(/Settings \(or Menu\).*Linked devices/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "I removed it; erase local data" }));
    expect(screen.getByText(/AgenticOS cannot verify the remote logout/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Erase local data" }));
    expect(personal.eraseAfterManualRemoval).toHaveBeenCalledTimes(1);
  });

  it("never renders an expired raw pairing payload", async () => {
    const user = userEvent.setup();
    mockHooks({
      ...STATUS,
      state: "pairing",
      qr_expires_at: new Date(Date.now() + 60_000).toISOString(),
    });
    vi.mocked(getPersonalWhatsAppQr).mockResolvedValue({
      qr_code: "synthetic-pairing-payload",
      expires_at: new Date(Date.now() - 1_000).toISOString(),
    });
    const { container } = render(<PersonalWhatsAppCard />);
    await user.click(screen.getByRole("button", { name: "Show pairing code" }));

    expect(await screen.findByText(/This pairing code expired/)).toBeVisible();
    expect(screen.queryByRole("img", { name: "WhatsApp device pairing code" })).toBeNull();
    expect(container.innerHTML).not.toContain("synthetic-pairing-payload");
    expect(window.location.href).not.toContain("synthetic-pairing-payload");
  });

  it("clears a displayed QR when it expires", async () => {
    vi.useFakeTimers({ now: 1_700_000_000_000 });
    mockHooks({
      ...STATUS,
      state: "pairing",
      qr_expires_at: new Date(Date.now() + 60_000).toISOString(),
    });
    vi.mocked(getPersonalWhatsAppQr).mockResolvedValue({
      qr_code: "synthetic-pairing-payload",
      expires_at: new Date(Date.now() + 1_500).toISOString(),
    });
    const { container } = render(<PersonalWhatsAppCard />);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Show pairing code" }));
    });
    expect(screen.getByRole("img", { name: "WhatsApp device pairing code" })).toBeVisible();
    expect(container.innerHTML).not.toContain("synthetic-pairing-payload");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_000);
    });
    expect(screen.queryByRole("img", { name: "WhatsApp device pairing code" })).toBeNull();
    expect(screen.getByText(/This pairing code expired/)).toBeVisible();
  });

  it("aborts a QR request and clears an already shown QR when the organization changes", async () => {
    const user = userEvent.setup();
    let signal: AbortSignal | undefined;
    let resolveQr: ((value: { qr_code: string; expires_at: string }) => void) | undefined;
    vi.mocked(getPersonalWhatsAppQr).mockImplementation((requestSignal) => {
      signal = requestSignal;
      return new Promise((resolve) => {
        resolveQr = resolve;
      });
    });
    const personal = mockHooks({
      ...STATUS,
      state: "pairing",
      qr_expires_at: new Date(Date.now() + 60_000).toISOString(),
    });
    const view = render(<PersonalWhatsAppCard />);
    await user.click(screen.getByRole("button", { name: "Show pairing code" }));
    expect(signal?.aborted).toBe(false);

    vi.mocked(usePersonalWhatsApp).mockReturnValue({
      ...personal,
      activeOrgId: "org-2",
    } as unknown as ReturnType<typeof usePersonalWhatsApp>);
    view.rerender(<PersonalWhatsAppCard />);
    await waitFor(() => expect(signal?.aborted).toBe(true));
    await act(async () => {
      resolveQr?.({
        qr_code: "stale-org-payload",
        expires_at: new Date(Date.now() + 60_000).toISOString(),
      });
    });
    expect(screen.queryByRole("img", { name: "WhatsApp device pairing code" })).toBeNull();
    expect(view.container.innerHTML).not.toContain("stale-org-payload");
  });

  it("discards a QR response when pairing ends while the request is in flight", async () => {
    const user = userEvent.setup();
    let resolveQr: ((value: { qr_code: string; expires_at: string }) => void) | undefined;
    vi.mocked(getPersonalWhatsAppQr).mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveQr = resolve;
        }),
    );
    const personal = mockHooks({
      ...STATUS,
      state: "pairing",
      qr_expires_at: new Date(Date.now() + 60_000).toISOString(),
    });
    const view = render(<PersonalWhatsAppCard />);
    await user.click(screen.getByRole("button", { name: "Show pairing code" }));

    vi.mocked(usePersonalWhatsApp).mockReturnValue({
      ...personal,
      status: { ...STATUS, state: "linked" },
    } as unknown as ReturnType<typeof usePersonalWhatsApp>);
    view.rerender(<PersonalWhatsAppCard />);
    await act(async () => {
      resolveQr?.({
        qr_code: "stale-state-payload",
        expires_at: new Date(Date.now() + 60_000).toISOString(),
      });
    });

    expect(screen.queryByRole("img", { name: "WhatsApp device pairing code" })).toBeNull();
    expect(view.container.innerHTML).not.toContain("stale-state-payload");
  });

  it("aborts QR work on unmount and clears a shown code when unlink begins", async () => {
    const user = userEvent.setup();
    let signal: AbortSignal | undefined;
    vi.mocked(getPersonalWhatsAppQr).mockImplementation((requestSignal) => {
      signal = requestSignal;
      return new Promise(() => {});
    });
    const personal = mockHooks({
      ...STATUS,
      state: "pairing",
      qr_expires_at: new Date(Date.now() + 60_000).toISOString(),
    });
    const view = render(<PersonalWhatsAppCard />);
    await user.click(screen.getByRole("button", { name: "Show pairing code" }));
    view.unmount();
    expect(signal?.aborted).toBe(true);

    vi.mocked(getPersonalWhatsAppQr).mockResolvedValue({
      qr_code: "synthetic-pairing-payload",
      expires_at: new Date(Date.now() + 60_000).toISOString(),
    });
    const second = render(<PersonalWhatsAppCard />);
    await user.click(screen.getByRole("button", { name: "Show pairing code" }));
    expect(screen.getByRole("img", { name: "WhatsApp device pairing code" })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Cancel pairing" }));
    await user.click(screen.getByRole("button", { name: "Unlink account" }));
    expect(screen.queryByRole("img", { name: "WhatsApp device pairing code" })).toBeNull();
    expect(personal.unlink).toHaveBeenCalledTimes(1);
    second.unmount();
  });
});
