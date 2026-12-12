"use client";

import { useState } from "react";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocale, useTranslations } from "next-intl";
import { toast } from "sonner";

import { PageHeader } from "@/components/dashboard/page-header";
import { CatalogLoading } from "@/components/states/catalog-loading";
import { ErrorState } from "@/components/states";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  Checkbox,
  Input,
  Label,
  NativeSelect,
  Switch,
} from "@/components/ui";
import { getErrorMessage } from "@/lib/api-error";
import {
  cancelBot,
  deleteRecordingAudio,
  getBotSettings,
  getMeetingSettings,
  getRecording,
  getRecordingSettings,
  listBots,
  listMeetings,
  listRecordings,
  optInBot,
  retryRecording,
  setMeetingSync,
  syncMeetings,
  updateBotSettings,
  updateRecordingSettings,
  uploadRecording,
  type Meeting,
  type MeetingBot,
  type MeetingRecording,
} from "@/lib/meetings-api";
import { useOrgStore } from "@/stores/org-store";

export default function MeetingsPage() {
  const t = useTranslations("meetings");
  const tErrors = useTranslations("errors");
  const locale = useLocale();
  const queryClient = useQueryClient();

  const settings = useQuery({ queryKey: ["meetings", "settings"], queryFn: getMeetingSettings });
  const meetings = useQuery({ queryKey: ["meetings", "upcoming"], queryFn: listMeetings });
  const bots = useQuery({ queryKey: ["meetings", "bots"], queryFn: listBots });
  const botSettings = useQuery({ queryKey: ["meetings", "bot-settings"], queryFn: getBotSettings });

  const refresh = () => queryClient.invalidateQueries({ queryKey: ["meetings"] });
  const toggle = useMutation({
    mutationFn: ({ connectionId, enabled }: { connectionId: string; enabled: boolean }) =>
      setMeetingSync(connectionId, enabled),
    onSuccess: refresh,
    onError: (error) => toast.error(getErrorMessage(error, tErrors)),
  });
  const sync = useMutation({
    mutationFn: syncMeetings,
    onSuccess: refresh,
    onError: (error) => toast.error(getErrorMessage(error, tErrors)),
  });

  const when = new Intl.DateTimeFormat(locale, {
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
  });
  const time = new Intl.DateTimeFormat(locale, { hour: "numeric", minute: "2-digit" });

  const orgOff = settings.data !== undefined && !settings.data.meetings_enabled;
  const accounts = settings.data?.accounts ?? [];
  const anyOn = accounts.some((account) => account.is_enabled);

  return (
    <div className="mx-auto w-full max-w-4xl space-y-6 p-6">
      <PageHeader title={t("title")} />
      {settings.isLoading || meetings.isLoading ? (
        <CatalogLoading />
      ) : settings.isError || meetings.isError ? (
        <ErrorState />
      ) : (
        <>
          <Card>
            <CardHeader>
              <CardTitle>{t("calendars")}</CardTitle>
            </CardHeader>
            <CardContent className="space-y-3">
              {orgOff ? (
                <p className="text-sm text-muted-foreground">{t("orgOff")}</p>
              ) : accounts.length === 0 ? (
                <p className="text-sm text-muted-foreground">{t("noAccounts")}</p>
              ) : (
                accounts.map((account) => (
                  <div
                    key={account.connection_id}
                    className="flex items-center justify-between gap-4"
                  >
                    <div className="min-w-0">
                      <p className="truncate text-sm font-medium">
                        {account.account_email ?? account.label ?? t(account.provider)}
                      </p>
                      {account.last_error ? (
                        <p className="truncate text-sm text-destructive">{account.last_error}</p>
                      ) : null}
                    </div>
                    <Switch
                      aria-label={account.account_email ?? t(account.provider)}
                      checked={account.is_enabled}
                      disabled={toggle.isPending}
                      onCheckedChange={(enabled) =>
                        toggle.mutate({ connectionId: account.connection_id, enabled })
                      }
                    />
                  </div>
                ))
              )}
              {anyOn && !orgOff ? (
                <Button variant="outline" onClick={() => sync.mutate()} disabled={sync.isPending}>
                  {t("syncNow")}
                </Button>
              ) : null}
            </CardContent>
          </Card>

          {!orgOff ? <RecordingsCard meetings={meetings.data ?? []} /> : null}
          {!orgOff ? <BotSettingsCard /> : null}

          {(meetings.data ?? []).length === 0 ? (
            <p className="text-sm text-muted-foreground">{t("empty")}</p>
          ) : (
            <div className="space-y-3">
              {(meetings.data ?? []).map((meeting) => (
                <MeetingRow
                  key={meeting.id}
                  meeting={meeting}
                  bot={(bots.data ?? []).find((bot) => bot.meeting_id === meeting.id)}
                  botReady={Boolean(
                    botSettings.data?.bot_enabled && botSettings.data?.configured,
                  )}
                  when={when}
                  time={time}
                  joinLabel={t("join")}
                  untitled={t("untitled")}
                />
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}

function MeetingRow({
  meeting,
  bot,
  botReady,
  when,
  time,
  joinLabel,
  untitled,
}: {
  meeting: Meeting;
  bot: MeetingBot | undefined;
  botReady: boolean;
  when: Intl.DateTimeFormat;
  time: Intl.DateTimeFormat;
  joinLabel: string;
  untitled: string;
}) {
  const t = useTranslations("meetings");
  const tErrors = useTranslations("errors");
  const queryClient = useQueryClient();
  const [consent, setConsent] = useState(false);
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["meetings"] });
  const onError = (error: unknown) => toast.error(getErrorMessage(error, tErrors));
  const sendBot = useMutation({
    mutationFn: () => optInBot(meeting.id),
    onSuccess: refresh,
    onError,
  });
  const callOff = useMutation({ mutationFn: cancelBot, onSuccess: refresh, onError });
  const starts = new Date(meeting.starts_at);
  const ends = meeting.ends_at ? new Date(meeting.ends_at) : null;
  const botActive =
    bot !== undefined &&
    !["done", "join_failed", "waiting_room_timeout", "provider_error", "cancelled"].includes(
      bot.status,
    );
  return (
    <Card>
      <CardContent className="space-y-3 py-4">
        <div className="flex items-center justify-between gap-4">
          <div className="min-w-0 space-y-1">
            <p className="truncate font-medium">{meeting.subject || untitled}</p>
            <p className="text-sm text-muted-foreground">
              {when.format(starts)}
              {ends ? ` – ${time.format(ends)}` : ""}
              {meeting.organizer ? ` · ${meeting.organizer}` : ""}
              {meeting.location ? ` · ${meeting.location}` : ""}
            </p>
            {meeting.attendees.length > 0 ? (
              <p className="truncate text-sm text-muted-foreground">
                {meeting.attendees.join(", ")}
              </p>
            ) : null}
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {meeting.join_provider ? <Badge>{meeting.join_provider}</Badge> : null}
            {meeting.join_url ? (
              <Button asChild>
                <a href={meeting.join_url} target="_blank" rel="noreferrer">
                  {joinLabel}
                </a>
              </Button>
            ) : null}
          </div>
        </div>
        {bot ? (
          <div className="flex flex-wrap items-center gap-2">
            <Badge>{t(`botStatus_${bot.status}` as "botStatus_scheduled")}</Badge>
            <span className="text-sm text-muted-foreground">{bot.bot_name}</span>
            {bot.error_reason ? (
              <span className="text-sm text-destructive">{bot.error_reason}</span>
            ) : null}
            {botActive ? (
              <Button
                variant="outline"
                size="sm"
                onClick={() => callOff.mutate(bot.id)}
                disabled={callOff.isPending}
              >
                {t("cancelBot")}
              </Button>
            ) : null}
          </div>
        ) : null}
        {botReady && meeting.join_url && !botActive ? (
          <div className="flex flex-wrap items-center gap-3">
            <label className="flex items-center gap-2 text-sm">
              <Checkbox
                checked={consent}
                onCheckedChange={(checked) => setConsent(checked === true)}
              />
              {t("botConsent")}
            </label>
            <Button
              variant="outline"
              size="sm"
              onClick={() => sendBot.mutate()}
              disabled={!consent || sendBot.isPending}
            >
              {t("sendBot")}
            </Button>
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}

function BotSettingsCard() {
  const t = useTranslations("meetings");
  const tErrors = useTranslations("errors");
  const queryClient = useQueryClient();
  const settings = useQuery({ queryKey: ["meetings", "bot-settings"], queryFn: getBotSettings });
  const [name, setName] = useState<string | null>(null);
  const [apiKeyId, setApiKeyId] = useState<string | null>(null);
  const [webhookId, setWebhookId] = useState<string | null>(null);
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["meetings"] });
  const onError = (error: unknown) => toast.error(getErrorMessage(error, tErrors));
  const save = useMutation({
    mutationFn: (update: Parameters<typeof updateBotSettings>[0]) => updateBotSettings(update),
    onSuccess: () => {
      toast.success(t("botSettingsSaved"));
      refresh();
    },
    onError,
  });
  const data = settings.data;
  if (!data) return null;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("meetingBot")}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="flex items-center justify-between gap-4">
          <p className="text-sm font-medium">{t("botEnabled")}</p>
          <Switch
            aria-label={t("botEnabled")}
            checked={data.bot_enabled}
            disabled={save.isPending}
            onCheckedChange={(enabled) => save.mutate({ bot_enabled: enabled })}
          />
        </div>
        {data.bot_enabled && !data.configured ? (
          <p className="text-sm text-muted-foreground">{t("botNotConfigured")}</p>
        ) : null}
        <div className="flex flex-wrap items-end gap-3">
          <div className="space-y-1">
            <Label htmlFor="bot-provider">{t("botProvider")}</Label>
            <NativeSelect
              id="bot-provider"
              value={data.provider}
              onChange={(event) => save.mutate({ provider: event.target.value })}
            >
              <option value="recall">Recall.ai</option>
              <option value="fake">{t("botProviderFake")}</option>
            </NativeSelect>
          </div>
          <div className="space-y-1">
            <Label htmlFor="bot-region">{t("botRegion")}</Label>
            <NativeSelect
              id="bot-region"
              value={data.region}
              onChange={(event) => save.mutate({ region: event.target.value })}
            >
              {["us-west-2", "us-east-1", "eu-central-1", "ap-northeast-1"].map((region) => (
                <option key={region} value={region}>
                  {region}
                </option>
              ))}
            </NativeSelect>
          </div>
          <div className="space-y-1">
            <Label htmlFor="bot-name">{t("botName")}</Label>
            <Input
              id="bot-name"
              value={name ?? data.bot_name}
              onChange={(event) => setName(event.target.value)}
            />
          </div>
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <div className="space-y-1">
            <Label htmlFor="bot-api-key">{t("botApiKeySecret")}</Label>
            <Input
              id="bot-api-key"
              value={apiKeyId ?? data.api_key_secret_id ?? ""}
              onChange={(event) => setApiKeyId(event.target.value)}
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="bot-webhook-secret">{t("botWebhookSecret")}</Label>
            <Input
              id="bot-webhook-secret"
              value={webhookId ?? data.webhook_secret_id ?? ""}
              onChange={(event) => setWebhookId(event.target.value)}
            />
          </div>
          <Button
            variant="outline"
            disabled={save.isPending}
            onClick={() =>
              save.mutate({
                bot_name: name ?? data.bot_name,
                api_key_secret_id: (apiKeyId ?? data.api_key_secret_id ?? "") || null,
                webhook_secret_id: (webhookId ?? data.webhook_secret_id ?? "") || null,
              })
            }
          >
            {t("saveSettings")}
          </Button>
        </div>
        <p className="break-all text-sm text-muted-foreground">
          {t("botWebhookPath")}: {data.webhook_path}
        </p>
      </CardContent>
    </Card>
  );
}

const ACTIVE: MeetingRecording["status"][] = [
  "uploaded",
  "transcribing",
  "transcribed",
  "summarizing",
];

function RecordingsCard({ meetings }: { meetings: Meeting[] }) {
  const t = useTranslations("meetings");
  const tErrors = useTranslations("errors");
  const queryClient = useQueryClient();
  const organizationId = useOrgStore((state) => state.activeOrgId);
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [meetingId, setMeetingId] = useState("");
  const [consent, setConsent] = useState(false);
  const [percent, setPercent] = useState<number | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const [tableId, setTableId] = useState<string | null>(null);
  const [retention, setRetention] = useState<string | null>(null);

  const settings = useQuery({
    queryKey: ["meetings", "recording-settings"],
    queryFn: getRecordingSettings,
  });
  const recordings = useQuery({
    queryKey: ["meetings", "recordings"],
    queryFn: listRecordings,
    refetchInterval: (query) =>
      (query.state.data ?? []).some((recording) => ACTIVE.includes(recording.status))
        ? 5000
        : false,
  });
  const detail = useQuery({
    queryKey: ["meetings", "recording", openId],
    queryFn: () => getRecording(openId as string),
    enabled: openId !== null,
  });

  const refresh = () => queryClient.invalidateQueries({ queryKey: ["meetings"] });
  const onError = (error: unknown) => toast.error(getErrorMessage(error, tErrors));
  const upload = useMutation({
    mutationFn: () =>
      uploadRecording(file as File, {
        consentAttested: consent,
        title,
        meetingId: meetingId || null,
        organizationId,
        onPercent: setPercent,
        failed: t("uploadFailed"),
      }),
    onSuccess: () => {
      setFile(null);
      setTitle("");
      setMeetingId("");
      setConsent(false);
      setPercent(null);
      refresh();
    },
    onError: (error) => {
      setPercent(null);
      onError(error);
    },
  });
  const retry = useMutation({ mutationFn: retryRecording, onSuccess: refresh, onError });
  const removeAudio = useMutation({
    mutationFn: deleteRecordingAudio,
    onSuccess: refresh,
    onError,
  });
  const saveSettings = useMutation({
    mutationFn: () =>
      updateRecordingSettings({
        minutes_table_id: (tableId ?? settings.data?.minutes_table_id ?? "") || null,
        retention_days: Number(retention ?? settings.data?.retention_days ?? 30),
      }),
    onSuccess: () => {
      toast.success(t("settingsSaved"));
      refresh();
    },
    onError,
  });

  const statusLabel = (status: MeetingRecording["status"]) =>
    t(
      {
        uploaded: "statusUploaded",
        transcribing: "statusTranscribing",
        transcribed: "statusTranscribed",
        summarizing: "statusSummarizing",
        done: "statusDone",
        failed: "statusFailed",
      }[status] as "statusDone",
    );

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("recordings")}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        {settings.data && !settings.data.transcription_configured ? (
          <p className="text-sm text-muted-foreground">{t("transcriptionOff")}</p>
        ) : (
          <div className="space-y-3">
            <div className="flex flex-wrap items-end gap-3">
              <div className="space-y-1">
                <Label htmlFor="recording-file">{t("uploadRecording")}</Label>
                <Input
                  id="recording-file"
                  type="file"
                  accept="audio/*,video/mp4,video/webm,video/quicktime,.m4a,.mp3,.wav,.ogg,.flac,.mov"
                  onChange={(event) => setFile(event.target.files?.[0] ?? null)}
                />
              </div>
              <div className="space-y-1">
                <Label htmlFor="recording-title">{t("recordingTitle")}</Label>
                <Input
                  id="recording-title"
                  value={title}
                  onChange={(event) => setTitle(event.target.value)}
                />
              </div>
              <div className="space-y-1">
                <Label htmlFor="recording-meeting">{t("recordingMeeting")}</Label>
                <NativeSelect
                  id="recording-meeting"
                  value={meetingId}
                  onChange={(event) => setMeetingId(event.target.value)}
                >
                  <option value="">{t("noMeeting")}</option>
                  {meetings.map((meeting) => (
                    <option key={meeting.id} value={meeting.id}>
                      {meeting.subject || t("untitled")}
                    </option>
                  ))}
                </NativeSelect>
              </div>
            </div>
            <label className="flex items-center gap-2 text-sm">
              <Checkbox
                checked={consent}
                onCheckedChange={(checked) => setConsent(checked === true)}
              />
              {t("consent")}
            </label>
            <Button
              onClick={() => upload.mutate()}
              disabled={!file || !consent || upload.isPending}
            >
              {upload.isPending && percent !== null
                ? t("uploading", { percent })
                : t("upload")}
            </Button>
          </div>
        )}

        {(recordings.data ?? []).length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("noRecordings")}</p>
        ) : (
          <div className="space-y-3">
            {(recordings.data ?? []).map((recording) => (
              <div key={recording.id} className="space-y-2 border-t pt-3">
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    className="min-w-0 flex-1 truncate text-left text-sm font-medium"
                    onClick={() => setOpenId(openId === recording.id ? null : recording.id)}
                  >
                    {recording.title || recording.filename}
                  </button>
                  <Badge>{statusLabel(recording.status)}</Badge>
                  {recording.diarized ? <Badge>{t("speakerLabels")}</Badge> : null}
                  {recording.audio_deleted_at ? (
                    <span className="text-sm text-muted-foreground">{t("audioDeleted")}</span>
                  ) : null}
                  {recording.status === "failed" || recording.minutes_error ? (
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => retry.mutate(recording.id)}
                      disabled={retry.isPending}
                    >
                      {t("retry")}
                    </Button>
                  ) : null}
                  {!recording.audio_deleted_at && !ACTIVE.includes(recording.status) ? (
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => removeAudio.mutate(recording.id)}
                      disabled={removeAudio.isPending}
                    >
                      {t("deleteAudio")}
                    </Button>
                  ) : null}
                </div>
                {recording.error_reason ? (
                  <p className="text-sm text-destructive">{recording.error_reason}</p>
                ) : null}
                {recording.minutes_error ? (
                  <p className="text-sm text-muted-foreground">{recording.minutes_error}</p>
                ) : null}
                {openId === recording.id && detail.data ? (
                  <div className="space-y-3 text-sm">
                    {detail.data.summary ? (
                      <>
                        <div>
                          <p className="font-medium">{t("summary")}</p>
                          <p className="whitespace-pre-wrap">{detail.data.summary.summary}</p>
                        </div>
                        {detail.data.summary.decisions.length > 0 ? (
                          <div>
                            <p className="font-medium">{t("decisions")}</p>
                            <ul className="list-disc pl-5">
                              {detail.data.summary.decisions.map((decision) => (
                                <li key={decision}>{decision}</li>
                              ))}
                            </ul>
                          </div>
                        ) : null}
                        {detail.data.summary.actions.length > 0 ? (
                          <div>
                            <p className="font-medium">{t("actions")}</p>
                            <ul className="list-disc pl-5">
                              {detail.data.summary.actions.map((action) => (
                                <li key={action.task}>
                                  {action.task}
                                  {action.owner ? ` — ${action.owner}` : ""}
                                  {action.due ? ` (${action.due})` : ""}
                                </li>
                              ))}
                            </ul>
                          </div>
                        ) : null}
                        {detail.data.summary.open_questions.length > 0 ? (
                          <div>
                            <p className="font-medium">{t("openQuestions")}</p>
                            <ul className="list-disc pl-5">
                              {detail.data.summary.open_questions.map((question) => (
                                <li key={question}>{question}</li>
                              ))}
                            </ul>
                          </div>
                        ) : null}
                      </>
                    ) : null}
                    {detail.data.transcript ? (
                      <div>
                        <p className="font-medium">{t("transcript")}</p>
                        <p className="whitespace-pre-wrap">{detail.data.transcript}</p>
                      </div>
                    ) : null}
                  </div>
                ) : null}
              </div>
            ))}
          </div>
        )}

        <div className="space-y-3 border-t pt-3">
          <p className="text-sm font-medium">{t("recordingSettings")}</p>
          {settings.data?.transcription_configured ? (
            <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
              <span>
                {settings.data.transcription_provider} · {settings.data.transcription_model}
              </span>
              {settings.data.transcription_diarization ? (
                <Badge>{t("speakerLabels")}</Badge>
              ) : null}
            </div>
          ) : null}
          <div className="flex flex-wrap items-end gap-3">
            <div className="space-y-1">
              <Label htmlFor="minutes-table">{t("minutesTableId")}</Label>
              <Input
                id="minutes-table"
                value={tableId ?? settings.data?.minutes_table_id ?? ""}
                onChange={(event) => setTableId(event.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="retention-days">{t("retentionDays")}</Label>
              <Input
                id="retention-days"
                type="number"
                min={0}
                value={retention ?? settings.data?.retention_days ?? 30}
                onChange={(event) => setRetention(event.target.value)}
              />
            </div>
            <Button
              variant="outline"
              onClick={() => saveSettings.mutate()}
              disabled={saveSettings.isPending}
            >
              {t("saveSettings")}
            </Button>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}
