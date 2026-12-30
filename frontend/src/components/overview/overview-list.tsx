"use client";

import Link from "next/link";
import { ChevronDown } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import { useState } from "react";

import { ConversationAgents } from "@/components/agents/conversation-agents";
import { Badge } from "@/components/ui/badge";
import { SearchInput } from "@/components/ui/list-controls";
import { NativeSelect } from "@/components/ui/native-select";
import { usePermissions } from "@/hooks/use-permissions";
import type { Overview, OverviewItem, OverviewStatus } from "@/lib/overview-api";
import {
  needsPerson,
  OVERVIEW_STATUSES,
  overviewMatches,
  overviewSections,
  type OverviewGrouping,
  type OverviewSection,
} from "@/lib/overview-list";
import { cn, timeAgo } from "@/lib/utils";
import { useOrgStore } from "@/stores/org-store";
import { Perm } from "@/types/permissions";

import { FollowUps, type FollowUpActions } from "./follow-ups";
import { OverviewStatusBadge } from "./overview-status";

/** The person's chats and tasks in groups, with what waits on them first. */
export function OverviewList({
  overview,
  followUpActions,
  onOpen,
}: {
  overview: Overview;
  followUpActions: FollowUpActions;
  onOpen: (conversationId: string) => void;
}) {
  const t = useTranslations("overview");
  const tStatus = useTranslations("overview.status");
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState<OverviewStatus | "all">("all");
  const [grouping, setGrouping] = useState<OverviewGrouping>("topic");
  const sections = overviewSections(
    overview,
    overviewMatches(overview, { search, status }),
    grouping,
  );
  const filters = (["all", ...OVERVIEW_STATUSES] as const)
    .map((value) => ({
      value,
      count:
        value === "all"
          ? overview.items.length
          : overview.items.filter((item) => item.status === value).length,
    }))
    .filter(({ value, count }) => value === "all" || value === status || count > 0);
  return (
    <>
      <div className="shrink-0 space-y-2 px-4 pt-4 pb-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2
            tabIndex={-1}
            data-overview-list
            className="me-auto text-base font-semibold outline-none"
          >
            {t("list")}
          </h2>
          <SearchInput
            value={search}
            onChange={setSearch}
            placeholder={t("search")}
            className="w-full sm:w-52"
          />
          <NativeSelect
            aria-label={t("groupBy")}
            value={grouping}
            onChange={(event) => setGrouping(event.target.value as OverviewGrouping)}
            className="w-auto"
          >
            <option value="topic">{t("byTopic")}</option>
            <option value="status">{t("byStatus")}</option>
            <option value="agent">{t("byAgent")}</option>
          </NativeSelect>
        </div>
        <div
          role="group"
          aria-label={t("show")}
          className="-mx-1 flex scrollbar-none gap-1 overflow-x-auto px-1 py-1"
        >
          {filters.map(({ value, count }) => (
            <button
              key={value}
              type="button"
              aria-pressed={status === value}
              onClick={() => setStatus(value)}
              className={cn(
                "touch:min-h-10 focus-visible:ring-ring min-h-8 shrink-0 rounded-full px-3 text-sm focus-visible:ring-2 focus-visible:outline-none",
                status === value
                  ? "bg-accent text-foreground font-medium"
                  : "text-muted-foreground hover:bg-muted",
              )}
            >
              {t("filter", { name: value === "all" ? t("all") : tStatus(value), count })}
            </button>
          ))}
        </div>
      </div>
      <div className="min-h-0 flex-1 scrollbar-thin space-y-3 overflow-y-auto overscroll-contain px-4 pb-6">
        {/* A search or a filter is about the chats below, so it puts these away. */}
        {status === "all" && search.trim() === "" && (
          <FollowUps followUps={overview.follow_ups} actions={followUpActions} onOpen={onOpen} />
        )}
        {grouping === "topic" && overview.sorting !== "on" && overview.items.length > 0 && (
          <SortingOff sorting={overview.sorting} />
        )}
        {sections.map((section) => (
          <Section key={section.key} section={section} grouping={grouping} onOpen={onOpen} />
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

/** Why nothing is being grouped, and where whoever may change that changes it. */
function SortingOff({ sorting }: { sorting: Exclude<Overview["sorting"], "on"> }) {
  const t = useTranslations("overview");
  const organizationId = useOrgStore((state) => state.activeOrgId);
  const { can } = usePermissions();
  const mayTurnOn = sorting === "off" && can(Perm.orgSettings) && organizationId !== null;
  return (
    <p className="text-muted-foreground text-sm">
      {sorting === "opted_out" ? t("sortingOptedOut") : t("sortingOff")}{" "}
      {mayTurnOn && (
        <Link
          href={`/orgs/${organizationId}/members?tab=proactivity`}
          className="text-foreground underline underline-offset-4"
        >
          {t("turnOnSorting")}
        </Link>
      )}
    </p>
  );
}

function Section({
  section,
  grouping,
  onOpen,
}: {
  section: OverviewSection;
  grouping: OverviewGrouping;
  onOpen: (conversationId: string) => void;
}) {
  const t = useTranslations("overview");
  const tStatus = useTranslations("overview.status");
  const [open, setOpen] = useState(true);
  const waiting = section.items.filter(needsPerson).length;
  const name =
    section.status !== null
      ? tStatus(section.status)
      : (section.name ?? (grouping === "agent" ? t("noAgent") : t("ungrouped")));
  return (
    <section className="border-border bg-card overflow-hidden rounded-xl border">
      <h3>
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="hover:bg-muted/50 focus-visible:ring-ring flex w-full items-start gap-3 px-4 py-3 text-start focus-visible:ring-2 focus-visible:outline-none focus-visible:ring-inset"
        >
          <span className="min-w-0 flex-1">
            <span className="block text-sm font-semibold break-words">{name}</span>
            {section.reason && (
              <span className="text-muted-foreground mt-0.5 block text-sm font-normal">
                {section.reason}
              </span>
            )}
          </span>
          {waiting > 0 && grouping !== "status" ? (
            <Badge variant="warning">{t("waiting", { count: waiting })}</Badge>
          ) : (
            <span className="text-muted-foreground text-xs leading-6 tabular-nums">
              {section.items.length}
            </span>
          )}
          <ChevronDown
            aria-hidden
            className={cn(
              "text-muted-foreground mt-1 size-4 shrink-0 transition-transform",
              !open && "-rotate-90",
            )}
          />
        </button>
      </h3>
      {open && (
        <ul className="divide-border border-border divide-y border-t">
          {section.items.map((item) => (
            <li key={item.conversation_id}>
              <Row item={item} onOpen={() => onOpen(item.conversation_id)} />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function Row({ item, onOpen }: { item: OverviewItem; onOpen: () => void }) {
  const t = useTranslations("overview");
  const tTime = useTranslations("time");
  const locale = useLocale();
  const note =
    item.waiting_for !== null
      ? t(`waitingFor.${item.waiting_for}`)
      : timeAgo(item.active_at, tTime, locale);
  return (
    <button
      type="button"
      data-overview-chat={item.conversation_id}
      onClick={onOpen}
      className="hover:bg-muted/50 focus-visible:ring-ring flex w-full items-center gap-3 px-4 py-2.5 text-start focus-visible:ring-2 focus-visible:outline-none focus-visible:ring-inset"
    >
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
