/**
 * The signed-in person's detected meetings (#457).
 *
 * Read from their own opted-in calendar accounts; detection only.
 */

import { apiClient } from "./api-client";

export type MeetingProvider = "google_calendar" | "outlook_calendar";
export type JoinProvider = "zoom" | "meet" | "teams" | "other";

export interface Meeting {
  id: string;
  connection_id: string;
  provider: MeetingProvider;
  external_id: string;
  subject: string;
  starts_at: string;
  ends_at: string | null;
  organizer: string;
  attendees: string[];
  join_url: string;
  join_provider: JoinProvider | null;
  location: string;
  description: string;
  url: string;
  status: "scheduled" | "cancelled";
  last_seen_at: string;
}

export interface MeetingAccount {
  connection_id: string;
  provider: MeetingProvider;
  account_email: string | null;
  label: string | null;
  is_enabled: boolean;
  last_synced_at: string | null;
  last_error: string | null;
  consecutive_failures: number;
}

export interface MeetingSettings {
  meetings_enabled: boolean;
  accounts: MeetingAccount[];
}

interface Listed<T> {
  items: T[];
  total: number;
}

export async function listMeetings(): Promise<Meeting[]> {
  return (await apiClient.get<Listed<Meeting>>("/me/meetings")).items;
}

export async function getMeetingSettings(): Promise<MeetingSettings> {
  return apiClient.get<MeetingSettings>("/me/meetings/settings");
}

export async function setMeetingSync(
  connectionId: string,
  isEnabled: boolean,
): Promise<MeetingAccount> {
  return apiClient.put<MeetingAccount>(`/me/meetings/settings/${connectionId}`, {
    is_enabled: isEnabled,
  });
}

export async function syncMeetings(): Promise<void> {
  await apiClient.post("/me/meetings/sync", {});
}
