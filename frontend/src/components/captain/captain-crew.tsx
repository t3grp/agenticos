"use client";

import { useLocale, useTranslations } from "next-intl";
import { useState } from "react";

import { ConversationAgents } from "@/components/agents/conversation-agents";
import { OverviewStatusBadge } from "@/components/overview/overview-status";
import { SearchInput } from "@/components/ui/list-controls";
import { crewDigest, crewMatches, crewSections, type CrewBucket } from "@/lib/captain-crew";
import type { Overview, OverviewItem } from "@/lib/overview-api";
import { cn, timeAgo } from "@/lib/utils";

const DOT: Record<CrewBucket, string> = {
  needs: "bg-destructive",
  working: "bg-warning",
  done: "bg-success",
};

/**
 * The crew tree: digest chips, then Needs you, Working and Done. A thread
 * opens beside the Captain, never instead of it. Topic groups stay on the
 * row, so a thread keeps the subject it was grouped under.
 */
export function CaptainCrew({
  overview,
  onOpen,
}: {
  overview: Overview;
  onOpen: (conversationId: string) => void;
}) {
  const t = useTranslations("captain");
  const [search, setSearch] = useState("");
  const digest = crewDigest(overview);
  const sections = crewSections(crewMatches(overview, search));
  const groups = new Map(overview.groups.map((group) => [group.id, group.name]));
  return (
    <>
      <div className="shrink-0 space-y-3 px-4 pt-4 pb-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2
            tabIndex={-1}
            data-captain-crew
            className="me-auto text-base font-semibold outline-none"
          >
            {t("crew")}
          </h2>
          <SearchInput
            value={search}
            onChange={setSearch}
            placeholder={t("search")}
            className="w-full sm:w-52"
          />
        </div>
        <div className="flex flex-wrap gap-1.5" aria-label={t("digest")}>
          <Chip hot={digest.needs > 0}>{t("digestNeeds", { count: digest.needs })}</Chip>
          <Chip>{t("digestWorking", { count: digest.working })}</Chip>
          <Chip>{t("digestDone", { count: digest.done })}</Chip>
        </div>
      </div>
      <div className="min-h-0 flex-1 scrollbar-thin space-y-4 overflow-y-auto overscroll-contain px-4 pb-6">
        {sections.map((section) => (
          <section key={section.bucket} aria-label={t(`bucket.${section.bucket}`)}>
            <h3 className="text-muted-foreground mb-2 text-xs font-medium tracking-wide uppercase">
              {t(`bucket.${section.bucket}`)}
            </h3>
            <ul className="space-y-2">
              {section.items.map((item) => (
                <li key={item.conversation_id}>
                  <Row
                    item={item}
                    bucket={section.bucket}
                    group={item.group_id === null ? null : (groups.get(item.group_id) ?? null)}
                    onOpen={() => onOpen(item.conversation_id)}
                  />
                </li>
              ))}
            </ul>
          </section>
        ))}
        {sections.length === 0 && (
          <p className="text-muted-foreground px-4 py-10 text-center text-sm">
            {overview.items.length === 0 ? t("empty") : t("noMatches")}
          </p>
        )}
      </div>
    </>
  );
}

function Chip({ hot = false, children }: { hot?: boolean; children: string }) {
  return (
    <span
      className={cn(
        "rounded-full border px-2.5 py-1 text-xs",
        hot ? "border-destructive text-destructive font-semibold" : "border-border",
      )}
    >
      {children}
    </span>
  );
}

function Row({
  item,
  bucket,
  group,
  onOpen,
}: {
  item: OverviewItem;
  bucket: CrewBucket;
  group: string | null;
  onOpen: () => void;
}) {
  const t = useTranslations("captain");
  const tOverview = useTranslations("overview");
  const tTime = useTranslations("time");
  const locale = useLocale();
  const note =
    item.waiting_for !== null
      ? tOverview(`waitingFor.${item.waiting_for}`)
      : [group, timeAgo(item.active_at, tTime, locale)].filter(Boolean).join(" · ");
  return (
    <button
      type="button"
      data-captain-thread={item.conversation_id}
      onClick={onOpen}
      className="border-border bg-card hover:bg-muted/50 focus-visible:ring-ring flex w-full items-center gap-3 rounded-xl border px-4 py-3 text-start focus-visible:ring-2 focus-visible:outline-none"
    >
      <span aria-hidden className={cn("size-2 shrink-0 rounded-full", DOT[bucket])} />
      <ConversationAgents agents={item.agents} size="row" showName={false} compact />
      <span className="min-w-0 flex-1">
        <span
          className={cn(
            "line-clamp-2 text-sm break-words",
            item.status === "done" ? "text-muted-foreground" : "font-medium",
          )}
        >
          {item.title || t("untitled")}
        </span>
        <span className="text-muted-foreground block truncate text-xs">{note}</span>
      </span>
      <OverviewStatusBadge item={item} />
    </button>
  );
}
