import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  erasePersonalWhatsAppAfterManualRemoval,
  getPersonalWhatsAppStatus,
  startPersonalWhatsApp,
  unlinkPersonalWhatsApp,
  type PersonalWhatsAppStatus,
} from "@/lib/personal-whatsapp-api";
import { qk } from "@/lib/query-keys";
import { useOrgStore } from "@/stores";
import { usePersonalWhatsApp } from "./use-personal-whatsapp";

vi.mock("@/lib/personal-whatsapp-api", () => ({
  erasePersonalWhatsAppAfterManualRemoval: vi.fn(),
  getPersonalWhatsAppStatus: vi.fn(),
  startPersonalWhatsApp: vi.fn(),
  unlinkPersonalWhatsApp: vi.fn(),
}));

const UNLINKED: PersonalWhatsAppStatus = {
  available: true,
  state: "unlinked",
  qr_expires_at: null,
  unlink_status: "none",
  manual_removal_required: false,
};

const START_REQUEST = {
  agent_id: "agent-1",
  consent_version: "personal-whatsapp-v1",
  accepted_warnings: {
    terms_and_number_ban_risk: true,
    full_server_device_access: true,
    unofficial_protocol_breakage: true,
  },
} as const;

function setup() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return { client, wrapper };
}

beforeEach(() => {
  vi.clearAllMocks();
  useOrgStore.setState({ activeOrgId: "org-1" });
});

afterEach(() => {
  vi.useRealTimers();
  useOrgStore.setState({ activeOrgId: null });
});

describe("usePersonalWhatsApp", () => {
  it("loads the status for the active organization", async () => {
    vi.mocked(getPersonalWhatsAppStatus).mockResolvedValue(UNLINKED);
    const { wrapper } = setup();

    const { result } = renderHook(() => usePersonalWhatsApp(), { wrapper });

    expect(result.current.activeOrgId).toBe("org-1");
    expect(result.current.isLoading).toBe(true);
    expect(result.current.status).toBeNull();
    expect(result.current.error).toBeNull();
    await waitFor(() => expect(result.current.status).toEqual(UNLINKED));
    expect(result.current.isLoading).toBe(false);
    expect(result.current.error).toBeNull();
    expect(getPersonalWhatsAppStatus).toHaveBeenCalledTimes(1);
  });

  it("surfaces a status failure and hides any status", async () => {
    vi.mocked(getPersonalWhatsAppStatus).mockRejectedValue(new Error("status exploded"));
    const { wrapper } = setup();

    const { result } = renderHook(() => usePersonalWhatsApp(), { wrapper });

    await waitFor(() => expect(result.current.error).toBe("status exploded"));
    expect(result.current.status).toBeNull();
    expect(result.current.isLoading).toBe(false);
  });

  it("refresh refetches the status", async () => {
    vi.mocked(getPersonalWhatsAppStatus)
      .mockResolvedValueOnce(UNLINKED)
      .mockResolvedValueOnce({ ...UNLINKED, state: "linked" });
    const { wrapper } = setup();
    const { result } = renderHook(() => usePersonalWhatsApp(), { wrapper });
    await waitFor(() => expect(result.current.status).toEqual(UNLINKED));

    await act(async () => {
      await result.current.refresh();
    });

    expect(getPersonalWhatsAppStatus).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(result.current.status?.state).toBe("linked"));
  });

  it("polls while pairing and stops once linked", async () => {
    vi.useFakeTimers();
    vi.mocked(getPersonalWhatsAppStatus)
      .mockResolvedValueOnce({ ...UNLINKED, state: "pairing" })
      .mockResolvedValue({ ...UNLINKED, state: "linked" });
    const { wrapper } = setup();
    const { result } = renderHook(() => usePersonalWhatsApp(), { wrapper });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.status?.state).toBe("pairing");
    expect(getPersonalWhatsAppStatus).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });
    expect(getPersonalWhatsAppStatus).toHaveBeenCalledTimes(2);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(100);
    });
    expect(result.current.status?.state).toBe("linked");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(getPersonalWhatsAppStatus).toHaveBeenCalledTimes(2);
  });

  it("does not poll a settled status", async () => {
    vi.useFakeTimers();
    vi.mocked(getPersonalWhatsAppStatus).mockResolvedValue(UNLINKED);
    const { wrapper } = setup();
    const { result } = renderHook(() => usePersonalWhatsApp(), { wrapper });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.status).toEqual(UNLINKED);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(getPersonalWhatsAppStatus).toHaveBeenCalledTimes(1);
  });

  it("start records the starting state, clears the QR expiry, and revalidates", async () => {
    const pairing: PersonalWhatsAppStatus = {
      ...UNLINKED,
      state: "pairing",
      qr_expires_at: "2026-12-11T10:00:00.000Z",
    };
    vi.mocked(getPersonalWhatsAppStatus)
      .mockResolvedValueOnce({ ...UNLINKED, qr_expires_at: "2026-12-11T09:00:00.000Z" })
      .mockResolvedValueOnce(pairing);
    let resolveStart: (value: { state: "starting" }) => void = () => {};
    vi.mocked(startPersonalWhatsApp).mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveStart = resolve;
        }),
    );
    const { client, wrapper } = setup();
    const { result } = renderHook(() => usePersonalWhatsApp(), { wrapper });
    await waitFor(() => expect(result.current.status?.state).toBe("unlinked"));

    let startPromise: Promise<{ state: "starting" }> | undefined;
    act(() => {
      startPromise = result.current.start(START_REQUEST);
    });
    await waitFor(() => expect(result.current.isStarting).toBe(true));
    expect(startPersonalWhatsApp).toHaveBeenCalledWith(START_REQUEST);

    await act(async () => {
      resolveStart({ state: "starting" });
      await startPromise;
    });

    await waitFor(() => expect(result.current.isStarting).toBe(false));
    // The optimistic merge cleared the stale QR expiry before revalidation,
    // and the invalidated query then brought back the pairing status.
    expect(getPersonalWhatsAppStatus).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(result.current.status).toEqual(pairing));
    expect(client.getQueryData(qk.whatsappPersonal.status("org-1"))).toEqual(pairing);
  });

  it("start still succeeds when no status is cached yet", async () => {
    vi.mocked(getPersonalWhatsAppStatus).mockRejectedValue(new Error("status exploded"));
    vi.mocked(startPersonalWhatsApp).mockResolvedValue({ state: "starting" });
    const { wrapper } = setup();
    const { result } = renderHook(() => usePersonalWhatsApp(), { wrapper });
    await waitFor(() => expect(result.current.error).toBe("status exploded"));

    await act(async () => {
      await result.current.start(START_REQUEST);
    });

    expect(startPersonalWhatsApp).toHaveBeenCalledWith(START_REQUEST);
    expect(result.current.isStarting).toBe(false);
    // Revalidation ran and failed again, so the error is still what shows.
    expect(getPersonalWhatsAppStatus).toHaveBeenCalledTimes(2);
    expect(result.current.error).toBe("status exploded");
    expect(result.current.status).toBeNull();
  });

  it("unlink records the pending cleanup and revalidates", async () => {
    const linked: PersonalWhatsAppStatus = { ...UNLINKED, state: "linked" };
    const pending: PersonalWhatsAppStatus = {
      ...UNLINKED,
      state: "unlink_pending",
      unlink_status: "pending",
    };
    vi.mocked(getPersonalWhatsAppStatus)
      .mockResolvedValueOnce(linked)
      .mockResolvedValueOnce(pending);
    vi.mocked(unlinkPersonalWhatsApp).mockResolvedValue({
      state: "unlink_pending",
      unlink_status: "pending",
      manual_removal_required: false,
    });
    const { wrapper } = setup();
    const { result } = renderHook(() => usePersonalWhatsApp(), { wrapper });
    await waitFor(() => expect(result.current.status).toEqual(linked));

    await act(async () => {
      await result.current.unlink();
    });

    expect(unlinkPersonalWhatsApp).toHaveBeenCalledTimes(1);
    expect(result.current.isUnlinking).toBe(false);
    expect(getPersonalWhatsAppStatus).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(result.current.status).toEqual(pending));
  });

  it("erase after manual removal records the local erasure and revalidates", async () => {
    const manual: PersonalWhatsAppStatus = {
      ...UNLINKED,
      state: "manual_removal_required",
      unlink_status: "manual_removal_required",
      manual_removal_required: true,
    };
    const erased: PersonalWhatsAppStatus = {
      ...UNLINKED,
      unlink_status: "local_erased",
    };
    vi.mocked(getPersonalWhatsAppStatus)
      .mockResolvedValueOnce(manual)
      .mockResolvedValueOnce(erased);
    vi.mocked(erasePersonalWhatsAppAfterManualRemoval).mockResolvedValue({
      state: "unlinked",
      unlink_status: "local_erased",
      manual_removal_required: false,
    });
    const { wrapper } = setup();
    const { result } = renderHook(() => usePersonalWhatsApp(), { wrapper });
    await waitFor(() => expect(result.current.status).toEqual(manual));

    await act(async () => {
      await result.current.eraseAfterManualRemoval();
    });

    expect(erasePersonalWhatsAppAfterManualRemoval).toHaveBeenCalledTimes(1);
    expect(result.current.isErasing).toBe(false);
    expect(getPersonalWhatsAppStatus).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(result.current.status).toEqual(erased));
  });
});
