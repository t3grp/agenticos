"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocale, useTranslations } from "next-intl";
import { toast } from "sonner";

import { PageHeader } from "@/components/dashboard/page-header";
import { CatalogLoading } from "@/components/states/catalog-loading";
import { ErrorState } from "@/components/states";
import { Badge, Button, Card, CardContent, CardHeader, CardTitle, Switch } from "@/components/ui";
import { getErrorMessage } from "@/lib/api-error";
import {
  getMeetingSettings,
  listMeetings,
  setMeetingSync,
  syncMeetings,
  type Meeting,
} from "@/lib/meetings-api";

export default function MeetingsPage() {
  const t = useTranslations("meetings");
  const tErrors = useTranslations("errors");
  const locale = useLocale();
  const queryClient = useQueryClient();

  const settings = useQuery({ queryKey: ["meetings", "settings"], queryFn: getMeetingSettings });
  const meetings = useQuery({ queryKey: ["meetings", "upcoming"], queryFn: listMeetings });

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

          {(meetings.data ?? []).length === 0 ? (
            <p className="text-sm text-muted-foreground">{t("empty")}</p>
          ) : (
            <div className="space-y-3">
              {(meetings.data ?? []).map((meeting) => (
                <MeetingRow
                  key={meeting.id}
                  meeting={meeting}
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
  when,
  time,
  joinLabel,
  untitled,
}: {
  meeting: Meeting;
  when: Intl.DateTimeFormat;
  time: Intl.DateTimeFormat;
  joinLabel: string;
  untitled: string;
}) {
  const starts = new Date(meeting.starts_at);
  const ends = meeting.ends_at ? new Date(meeting.ends_at) : null;
  return (
    <Card>
      <CardContent className="flex items-center justify-between gap-4 py-4">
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
      </CardContent>
    </Card>
  );
}
