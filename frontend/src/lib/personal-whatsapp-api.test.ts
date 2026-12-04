import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiClient } from "@/lib/api-client";
import {
  erasePersonalWhatsAppAfterManualRemoval,
  getPersonalWhatsAppQr,
  getPersonalWhatsAppStatus,
  PERSONAL_WHATSAPP_CONSENT_VERSION,
  startPersonalWhatsApp,
  unlinkPersonalWhatsApp,
} from "./personal-whatsapp-api";

vi.mock("@/lib/api-client", () => ({
  apiClient: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}));

beforeEach(() => vi.clearAllMocks());

describe("personal WhatsApp API", () => {
  it("keeps status and QR reads out of browser caches", async () => {
    vi.mocked(apiClient.get).mockResolvedValue({});
    await getPersonalWhatsAppStatus();
    expect(apiClient.get).toHaveBeenNthCalledWith(1, "/me/whatsapp-personal", {
      cache: "no-store",
    });
    await getPersonalWhatsAppQr();
    expect(apiClient.get).toHaveBeenNthCalledWith(2, "/me/whatsapp-personal/qr", {
      cache: "no-store",
      signal: undefined,
    });
  });

  it("sends the versioned warning acceptance once without automatic retry", async () => {
    vi.mocked(apiClient.post).mockResolvedValue({ state: "starting" });
    const request = {
      agent_id: "agent-1",
      consent_version: PERSONAL_WHATSAPP_CONSENT_VERSION,
      accepted_warnings: {
        terms_and_number_ban_risk: true,
        full_server_device_access: true,
        unofficial_protocol_breakage: true,
      },
    } as const;
    await startPersonalWhatsApp(request);
    expect(apiClient.post).toHaveBeenCalledWith("/me/whatsapp-personal/start", request, {
      retryAfterRefresh: false,
    });
  });

  it("keeps unlink retry and manual erasure explicit", async () => {
    vi.mocked(apiClient.delete).mockResolvedValue({
      state: "unlink_pending",
      unlink_status: "pending",
      manual_removal_required: false,
    });
    vi.mocked(apiClient.post).mockResolvedValue({
      state: "unlinked",
      unlink_status: "local_erased",
      manual_removal_required: false,
    });

    await unlinkPersonalWhatsApp();
    expect(apiClient.delete).toHaveBeenCalledWith("/me/whatsapp-personal", {
      retryAfterRefresh: false,
    });
    await erasePersonalWhatsAppAfterManualRemoval();
    expect(apiClient.post).toHaveBeenCalledWith(
      "/me/whatsapp-personal/erase",
      { confirm_manual_device_removal: true },
      { retryAfterRefresh: false },
    );
  });
});
