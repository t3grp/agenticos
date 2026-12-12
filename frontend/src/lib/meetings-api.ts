/**
 * The signed-in person's detected meetings (#457).
 *
 * Read from their own opted-in calendar accounts, plus recordings they
 * upload themselves and bots they opt into a meeting.
 */

import { apiClient } from "./api-client";
import { postWithProgress } from "./upload-with-progress";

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

export type RecordingStatus =
  | "uploaded"
  | "transcribing"
  | "transcribed"
  | "summarizing"
  | "done"
  | "failed";

export interface MeetingAction {
  task: string;
  owner: string | null;
  due: string | null;
}

export interface MeetingMinutes {
  summary: string;
  decisions: string[];
  actions: MeetingAction[];
  open_questions: string[];
}

export interface MeetingRecording {
  id: string;
  meeting_id: string | null;
  title: string;
  meeting_at: string | null;
  filename: string;
  mime_type: string;
  size_bytes: number;
  duration_seconds: number | null;
  status: RecordingStatus;
  chunks_total: number;
  chunks_done: number;
  provider: string | null;
  model: string | null;
  diarized: boolean;
  summary: MeetingMinutes | null;
  minutes_table_id: string | null;
  minutes_record_id: string | null;
  minutes_error: string | null;
  source: string;
  error_stage: string | null;
  error_reason: string | null;
  audio_deleted_at: string | null;
  retention_delete_after: string | null;
  created_at: string;
}

export interface MeetingRecordingDetail extends MeetingRecording {
  transcript: string | null;
}

export interface RecordingSettings {
  meetings_enabled: boolean;
  minutes_table_id: string | null;
  minutes_columns: Record<string, string>;
  retention_days: number;
  max_upload_mb: number;
  transcription_configured: boolean;
  transcription_provider: string | null;
  transcription_model: string | null;
  transcription_diarization: boolean;
}

export async function getRecordingSettings(): Promise<RecordingSettings> {
  return apiClient.get<RecordingSettings>("/me/meetings/recording-settings");
}

export async function updateRecordingSettings(
  update: Partial<
    Pick<RecordingSettings, "minutes_table_id" | "minutes_columns" | "retention_days">
  >,
): Promise<RecordingSettings> {
  return apiClient.put<RecordingSettings>("/me/meetings/recording-settings", update);
}

export async function listRecordings(): Promise<MeetingRecording[]> {
  return (await apiClient.get<Listed<MeetingRecording>>("/me/meetings/recordings")).items;
}

export async function getRecording(id: string): Promise<MeetingRecordingDetail> {
  return apiClient.get<MeetingRecordingDetail>(`/me/meetings/recordings/${id}`);
}

export async function retryRecording(id: string): Promise<MeetingRecording> {
  return apiClient.post<MeetingRecording>(`/me/meetings/recordings/${id}/retry`, {});
}

export async function deleteRecordingAudio(id: string): Promise<MeetingRecording> {
  return apiClient.delete<MeetingRecording>(`/me/meetings/recordings/${id}`);
}

/** Upload one recording, reporting progress; the server queues transcription. */
export async function uploadRecording(
  file: File,
  {
    consentAttested,
    title,
    meetingId,
    organizationId,
    onPercent,
    failed,
  }: {
    consentAttested: boolean;
    title: string;
    meetingId: string | null;
    organizationId: string | null;
    onPercent: (percent: number | null) => void;
    failed: string;
  },
): Promise<MeetingRecording> {
  const form = new FormData();
  form.append("file", file);
  form.append("consent_attested", String(consentAttested));
  if (title) form.append("title", title);
  if (meetingId) form.append("meeting_id", meetingId);
  return (await postWithProgress("/me/meetings/recordings", form, {
    organizationId,
    onPercent,
    failed,
  })) as MeetingRecording;
}

export type BotStatus =
  | "scheduled"
  | "joining"
  | "waiting_room"
  | "recording"
  | "importing"
  | "done"
  | "join_failed"
  | "waiting_room_timeout"
  | "provider_error"
  | "cancelled";

export interface MeetingBot {
  id: string;
  meeting_id: string | null;
  provider: string;
  status: BotStatus;
  title: string;
  bot_name: string;
  notice: string;
  join_at: string;
  recording_id: string | null;
  error_reason: string | null;
  created_at: string;
}

export interface BotSettings {
  meetings_enabled: boolean;
  bot_enabled: boolean;
  provider: string;
  region: string;
  bot_name: string;
  api_key_secret_id: string | null;
  webhook_secret_id: string | null;
  configured: boolean;
  webhook_path: string;
}

export async function getBotSettings(): Promise<BotSettings> {
  return apiClient.get<BotSettings>("/me/meetings/bot-settings");
}

export async function updateBotSettings(
  update: Partial<
    Pick<
      BotSettings,
      "bot_enabled" | "provider" | "region" | "bot_name" | "api_key_secret_id" | "webhook_secret_id"
    >
  >,
): Promise<BotSettings> {
  return apiClient.put<BotSettings>("/me/meetings/bot-settings", update);
}

export async function listBots(): Promise<MeetingBot[]> {
  return (await apiClient.get<Listed<MeetingBot>>("/me/meetings/bots")).items;
}

export async function optInBot(meetingId: string): Promise<MeetingBot> {
  return apiClient.post<MeetingBot>(`/me/meetings/${meetingId}/bot`, {
    consent_attested: true,
  });
}

export async function cancelBot(botId: string): Promise<MeetingBot> {
  return apiClient.delete<MeetingBot>(`/me/meetings/bots/${botId}`);
}
