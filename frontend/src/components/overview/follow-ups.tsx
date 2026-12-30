"use client";

import { AlarmClock, Check, X } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { IconButton } from "@/components/ui/icon-button";
import type { FollowUp, FollowUpStatus, SnoozeUntil } from "@/lib/overview-api";

const SNOOZES: readonly SnoozeUntil[] = ["later", "tomorrow", "next_week"];

export interface FollowUpActions {
  settle: (followUp: FollowUp, status: Exclude<FollowUpStatus, "open">) => void;
  snooze: (followUp: FollowUp, until: SnoozeUntil) => void;
}

/** What the person said they would do, each with where they said it. Absent when nothing is open. */
export function FollowUps({
  followUps,
  actions,
  onOpen,
}: {
  followUps: readonly FollowUp[];
  actions: FollowUpActions;
  onOpen: (conversationId: string) => void;
}) {
  const t = useTranslations("overview.followUps");
  if (followUps.length === 0) return null;
  return (
    <section
      aria-label={t("title")}
      className="border-border bg-card overflow-hidden rounded-xl border"
    >
      <div className="flex items-baseline justify-between gap-3 px-4 py-3">
        <h3 className="text-sm font-semibold">{t("title")}</h3>
        <span className="text-muted-foreground text-xs tabular-nums">{followUps.length}</span>
      </div>
      <ul className="divide-border border-border divide-y border-t">
        {followUps.map((followUp) => (
          <li key={followUp.id}>
            <Row
              followUp={followUp}
              actions={actions}
              onOpen={() => onOpen(followUp.conversation_id)}
            />
          </li>
        ))}
      </ul>
    </section>
  );
}

function Row({
  followUp,
  actions,
  onOpen,
}: {
  followUp: FollowUp;
  actions: FollowUpActions;
  onOpen: () => void;
}) {
  const t = useTranslations("overview.followUps");
  const locale = useLocale();
  const { title } = followUp;
  const due = followUp.due_at === null ? null : new Date(followUp.due_at);
  const day = { weekday: "short", month: "short", day: "numeric" } as const;
  const when = due?.toLocaleString(
    locale,
    followUp.is_all_day ? day : { ...day, hour: "numeric", minute: "2-digit" },
  );
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2.5">
      <button
        type="button"
        data-overview-chat={followUp.conversation_id}
        onClick={onOpen}
        className="focus-visible:ring-ring min-w-0 flex-1 basis-56 rounded-sm text-start focus-visible:ring-2 focus-visible:outline-none"
      >
        <span className="line-clamp-2 text-sm font-medium break-words hover:underline">
          {title}
        </span>
        <span className="text-muted-foreground line-clamp-2 text-xs break-words">
          {t("said", { quote: followUp.quote })}
        </span>
      </button>
      {when && (
        <Badge variant={due! < new Date() ? "warning" : "outline"} className="shrink-0">
          {t(due! < new Date() ? "wasDue" : "due", { when })}
        </Badge>
      )}
      <div className="flex shrink-0 items-center gap-1">
        <Button
          variant="outline"
          size="sm"
          aria-label={t("doneNamed", { title })}
          onClick={() => actions.settle(followUp, "done")}
        >
          <Check className="size-4" aria-hidden />
          {t("done")}
        </Button>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <IconButton aria-label={t("snoozeNamed", { title })}>
              <AlarmClock className="size-4" aria-hidden />
            </IconButton>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            {SNOOZES.map((until) => (
              <DropdownMenuItem key={until} onSelect={() => actions.snooze(followUp, until)}>
                {t(`snooze.${until}`)}
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
        <IconButton
          aria-label={t("dismissNamed", { title })}
          onClick={() => actions.settle(followUp, "dismissed")}
        >
          <X className="size-4" aria-hidden />
        </IconButton>
      </div>
    </div>
  );
}
