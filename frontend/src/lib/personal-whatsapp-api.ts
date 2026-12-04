import { apiClient } from "@/lib/api-client";

export const PERSONAL_WHATSAPP_CONSENT_VERSION = "personal-whatsapp-v1";

export type PersonalWhatsAppState =
  | "unlinked"
  | "starting"
  | "pairing"
  | "linked"
  | "failed"
  | "unlink_pending"
  | "unlink_failed"
  | "manual_removal_required";

export type PersonalWhatsAppUnlinkStatus =
  | "none"
  | "pending"
  | "failed"
  | "manual_removal_required"
  | "local_erased";

export interface PersonalWhatsAppStatus {
  available: boolean;
  state: PersonalWhatsAppState;
  qr_expires_at: string | null;
  unlink_status: PersonalWhatsAppUnlinkStatus;
  manual_removal_required: boolean;
}

export interface PersonalWhatsAppQr {
  /** Raw pairing payload, held only in component memory and rendered locally as a QR. */
  qr_code: string;
  expires_at: string;
}

export interface StartPersonalWhatsAppRequest {
  agent_id: string;
  consent_version: typeof PERSONAL_WHATSAPP_CONSENT_VERSION;
  accepted_warnings: {
    terms_and_number_ban_risk: true;
    full_server_device_access: true;
    unofficial_protocol_breakage: true;
  };
}

export async function getPersonalWhatsAppStatus(): Promise<PersonalWhatsAppStatus> {
  return apiClient.get<PersonalWhatsAppStatus>("/me/whatsapp-personal", {
    cache: "no-store",
  });
}

export async function startPersonalWhatsApp(
  input: StartPersonalWhatsAppRequest,
): Promise<{ state: "starting" }> {
  return apiClient.post<{ state: "starting" }>("/me/whatsapp-personal/start", input, {
    retryAfterRefresh: false,
  });
}

/**
 * Fetch a short-lived pairing payload without putting it in the query cache.
 * The caller must render it locally and clear it when it expires or the state changes.
 */
export async function getPersonalWhatsAppQr(signal?: AbortSignal): Promise<PersonalWhatsAppQr> {
  return apiClient.get<PersonalWhatsAppQr>("/me/whatsapp-personal/qr", {
    cache: "no-store",
    signal,
  });
}

export async function unlinkPersonalWhatsApp(): Promise<{
  state: "unlink_pending" | "unlink_failed" | "manual_removal_required" | "unlinked";
  unlink_status: PersonalWhatsAppUnlinkStatus;
  manual_removal_required: boolean;
}> {
  return apiClient.delete<{
    state: "unlink_pending" | "unlink_failed" | "manual_removal_required" | "unlinked";
    unlink_status: PersonalWhatsAppUnlinkStatus;
    manual_removal_required: boolean;
  }>("/me/whatsapp-personal", { retryAfterRefresh: false });
}

export async function erasePersonalWhatsAppAfterManualRemoval(): Promise<{
  state: "unlinked";
  unlink_status: "local_erased";
  manual_removal_required: false;
}> {
  return apiClient.post<{
    state: "unlinked";
    unlink_status: "local_erased";
    manual_removal_required: false;
  }>(
    "/me/whatsapp-personal/erase",
    { confirm_manual_device_removal: true },
    { retryAfterRefresh: false },
  );
}
