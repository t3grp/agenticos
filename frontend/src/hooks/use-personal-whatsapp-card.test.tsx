import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useAgents } from "@/hooks/use-agents";
import { usePersonalWhatsApp } from "@/hooks/use-personal-whatsapp";
import { getPersonalWhatsAppQr, type PersonalWhatsAppStatus } from "@/lib/personal-whatsapp-api";
import type { Agent } from "@/types/agents";
import { usePersonalWhatsAppCard } from "./use-personal-whatsapp-card";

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

function mockHooks(status: PersonalWhatsAppStatus = STATUS) {
  const personal = {
    activeOrgId: "org-1",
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
    error: null,
    refetch: vi.fn(),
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

describe("usePersonalWhatsAppCard agent and QR guards", () => {
  it("surfaces the agents query error and blocks starting pairing", () => {
    mockHooks();
    vi.mocked(useAgents).mockReturnValue({
      agents: [],
      isLoading: false,
      error: new Error("agents exploded"),
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useAgents>);
    const { result } = renderHook(() => usePersonalWhatsAppCard());

    expect(result.current.agentsError).toBe("agents exploded");
    expect(result.current.agents).toEqual([]);
    expect(result.current.canStart).toBe(false);
  });

  it("does not request a pairing code when not pairing", async () => {
    mockHooks({ ...STATUS, state: "unlinked" });
    const { result } = renderHook(() => usePersonalWhatsAppCard());

    await act(async () => {
      await result.current.getQr();
    });

    expect(getPersonalWhatsAppQr).not.toHaveBeenCalled();
    expect(result.current.qrPayload).toBeNull();
    expect(result.current.qrLoading).toBe(false);
    expect(result.current.qrExpired).toBe(false);
    expect(result.current.qrError).toBe(false);
  });

  it("discards an already-expired pairing code", async () => {
    mockHooks({ ...STATUS, state: "pairing" });
    vi.mocked(getPersonalWhatsAppQr).mockResolvedValue({
      qr_code: "synthetic-expired-payload",
      expires_at: new Date(Date.now() - 60_000).toISOString(),
    });
    const { result } = renderHook(() => usePersonalWhatsAppCard());

    await act(async () => {
      await result.current.getQr();
    });

    expect(getPersonalWhatsAppQr).toHaveBeenCalledTimes(1);
    expect(result.current.qrExpired).toBe(true);
    expect(result.current.qrPayload).toBeNull();
    expect(result.current.qrLoading).toBe(false);
    expect(result.current.qrError).toBe(false);
  });
});

describe("usePersonalWhatsAppCard action failures", () => {
  it("reports a failed pairing-code request and stops loading", async () => {
    mockHooks({ ...STATUS, state: "pairing" });
    vi.mocked(getPersonalWhatsAppQr).mockRejectedValue(new Error("qr exploded"));
    const { result } = renderHook(() => usePersonalWhatsAppCard());

    await act(async () => {
      await result.current.getQr();
    });

    expect(getPersonalWhatsAppQr).toHaveBeenCalledTimes(1);
    expect(result.current.qrError).toBe(true);
    expect(result.current.qrLoading).toBe(false);
    expect(result.current.qrPayload).toBeNull();
    expect(result.current.actionError).toBeNull();
  });

  it("keeps the chosen agent and warnings when starting pairing fails", async () => {
    const personal = mockHooks();
    personal.start.mockRejectedValue(new Error("start exploded"));
    const { result } = renderHook(() => usePersonalWhatsAppCard());
    act(() => {
      result.current.setAgentId("agent-1");
      result.current.onWarningChange("terms_and_number_ban_risk", true);
      result.current.onWarningChange("full_server_device_access", true);
      result.current.onWarningChange("unofficial_protocol_breakage", true);
    });
    expect(result.current.canStart).toBe(true);

    await act(async () => {
      await result.current.start();
    });

    expect(personal.start).toHaveBeenCalledWith({
      agent_id: "agent-1",
      consent_version: "personal-whatsapp-v1",
      accepted_warnings: {
        terms_and_number_ban_risk: true,
        full_server_device_access: true,
        unofficial_protocol_breakage: true,
      },
    });
    expect(result.current.actionError).toBe("Could not start pairing. Please try again.");
    expect(result.current.agentId).toBe("agent-1");
    expect(result.current.warnings).toEqual({
      terms_and_number_ban_risk: true,
      full_server_device_access: true,
      unofficial_protocol_breakage: true,
    });
  });

  it("clears the chosen agent and warnings once pairing starts", async () => {
    const personal = mockHooks();
    const { result } = renderHook(() => usePersonalWhatsAppCard());
    act(() => {
      result.current.setAgentId("agent-1");
      result.current.onWarningChange("terms_and_number_ban_risk", true);
    });

    await act(async () => {
      await result.current.start();
    });

    expect(personal.start).toHaveBeenCalledTimes(1);
    expect(result.current.actionError).toBeNull();
    expect(result.current.agentId).toBe("");
    expect(result.current.warnings).toEqual({
      terms_and_number_ban_risk: false,
      full_server_device_access: false,
      unofficial_protocol_breakage: false,
    });
  });

  it("reports a failed unlink request", async () => {
    const personal = mockHooks({ ...STATUS, state: "linked" });
    personal.unlink.mockRejectedValue(new Error("unlink exploded"));
    const { result } = renderHook(() => usePersonalWhatsAppCard());

    await act(async () => {
      await result.current.unlink();
    });

    expect(personal.unlink).toHaveBeenCalledTimes(1);
    expect(result.current.actionError).toBe("Could not request unlink. Try again.");
  });

  it("reports a failed local erasure", async () => {
    const personal = mockHooks({
      ...STATUS,
      state: "manual_removal_required",
      unlink_status: "manual_removal_required",
      manual_removal_required: true,
    });
    personal.eraseAfterManualRemoval.mockRejectedValue(new Error("erase exploded"));
    const { result } = renderHook(() => usePersonalWhatsAppCard());

    await act(async () => {
      await result.current.eraseAfterManualRemoval();
    });

    expect(personal.eraseAfterManualRemoval).toHaveBeenCalledTimes(1);
    expect(result.current.actionError).toBe(
      "Could not erase local data. Try again after confirming device removal.",
    );
  });
});
