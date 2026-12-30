"use client";

import { useQueryClient } from "@tanstack/react-query";
import { Bot } from "lucide-react";
import { useTranslations } from "next-intl";
import { useId, useRef, useState, type MouseEvent } from "react";

import { isRunnable } from "@/components/chat/agent-picker";
import { PageHeader } from "@/components/dashboard/page-header";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { NativeSelect } from "@/components/ui/native-select";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useAgents } from "@/hooks/use-agents";
import { useOverview } from "@/hooks/use-overview";
import { useUrlOverlay } from "@/hooks/use-url-state";
import { ROUTES } from "@/lib/constants";
import { linkedChat, needsPerson } from "@/lib/overview-list";
import { SAFE_AREA_CLEARANCE } from "@/lib/page-clearance";
import { qk } from "@/lib/query-keys";
import { cn } from "@/lib/utils";
import { useUnsavedChangesStore } from "@/stores/unsaved-changes-store";

import { ONGOING, OPENED } from "./chat-guards";
import { OverviewChat } from "./overview-chat";
import { OverviewDetail } from "./overview-detail";
import { OverviewList } from "./overview-list";

type Pane = "chat" | "tasks";

/**
 * Overview: one ongoing chat with the person's own agent on the left, which says
 * what started waiting on them, and everything they have going on the right, in
 * groups. A chat opened from either side opens on the right, whole, so an approval
 * is decided without leaving the page. On a phone the two sides are tabs; both stay
 * mounted, so changing tabs keeps a half-written message.
 */
export function OverviewPage() {
  const t = useTranslations("overview");
  const common = useTranslations("common");
  const {
    scope,
    overview,
    error,
    retry,
    openFailed,
    reopen,
    chooseAgent,
    choosingAgent,
    move,
    followUpActions,
  } = useOverview();
  const { agents, isLoading: agentsLoading, error: agentsError } = useAgents();
  const client = useQueryClient();
  const leave = useUnsavedChangesStore((state) => state.leave);
  // In the address, so a reload keeps the chat and the browser's Back closes it.
  const [param, address] = useUrlOverlay("chat");
  const [pane, setPane] = useState<Pane>(param === null ? "chat" : "tasks");
  // Whose page the opened chat belongs to: another organization's never follows a switch.
  const [owner, setOwner] = useState<{ scope: string; id: string } | null>(null);
  const list = useRef<HTMLDivElement>(null);
  const id = useId();

  if (error)
    return (
      <ErrorState
        className="m-5"
        description={t("failed")}
        cta={{ label: common("retry"), onClick: retry }}
      />
    );
  if (!overview) return <LoadingState variant="skeleton-list" rows={6} className="p-5" />;

  if (param !== null && owner?.id !== param) setOwner({ scope, id: param });
  // The ongoing chat is already on the left; two copies of one chat never sit side by side.
  const openedId =
    param !== null && owner?.scope === scope && param !== overview.conversation_id ? param : null;
  const waiting = overview.items.filter(needsPerson).length;
  const choices = agents.filter((agent) => isRunnable(agent) && agent.status === "published");
  const show = (id: string) => {
    if (id === overview.conversation_id) return setPane("chat");
    // A copy just made is not in the list yet: read it now, not at the next refresh.
    if (!overview.items.some((item) => item.conversation_id === id)) retry();
    address.open(id);
    setPane("tasks");
  };
  // Opening another chat closes the one there, so what is still queued in it is asked about.
  const open = (id: string) => leave(() => show(id), [OPENED]);
  const back = () =>
    leave(() => {
      const id = openedId;
      address.close();
      // The row the person came from, once the list is drawn again; its heading when
      // the row has gone, so focus never falls back to the top of the page.
      requestAnimationFrame(() => {
        const row = [
          ...(list.current?.querySelectorAll<HTMLElement>("[data-overview-chat]") ?? []),
        ].find((candidate) => candidate.dataset.overviewChat === id);
        (row ?? list.current?.querySelector<HTMLElement>("[data-overview-list]"))?.focus();
      });
    }, [OPENED]);
  // A chat the agent links to opens beside it, not instead of it. A new tab or
  // window stays the browser's.
  const onLink = (event: MouseEvent) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)
      return;
    const anchor = (event.target as Element).closest("a");
    const id = linkedChat(anchor?.getAttribute("href") ?? null, window.location.origin);
    if (id === null || id === overview.conversation_id) return;
    event.preventDefault();
    event.stopPropagation();
    open(id);
  };

  return (
    <div className={cn("flex min-h-0 min-w-0 flex-1 flex-col", SAFE_AREA_CLEARANCE)}>
      <PageHeader
        className="border-border border-b px-4 py-3 sm:px-6"
        title={t("title")}
        description={t("description")}
        actions={
          choices.length > 0 ? (
            <NativeSelect
              aria-label={t("agent")}
              data-tour="overview-agent"
              value={overview.agent_id ?? ""}
              disabled={choosingAgent}
              onChange={(event) => {
                const agentId = event.target.value;
                leave(() => chooseAgent(agentId), [ONGOING]);
              }}
              className="w-auto max-w-56"
            >
              {overview.agent_id === null && (
                <option value="" disabled>
                  {t("chooseAgent")}
                </option>
              )}
              {choices.map((agent) => (
                <option key={agent.id} value={agent.id}>
                  {agent.name}
                </option>
              ))}
            </NativeSelect>
          ) : undefined
        }
      />
      <Tabs
        value={pane}
        onValueChange={(next) => setPane(next as Pane)}
        className="shrink-0 px-4 py-2 lg:hidden"
      >
        <TabsList aria-label={t("title")} className="w-full">
          <TabsTrigger value="chat" aria-controls={`${id}-chat`} className="flex-1">
            {t("chat")}
          </TabsTrigger>
          <TabsTrigger value="tasks" aria-controls={`${id}-tasks`} className="flex-1 gap-2">
            {t("tasks")}
            {waiting > 0 && <Badge variant="warning">{waiting}</Badge>}
          </TabsTrigger>
        </TabsList>
      </Tabs>
      <div className="grid min-h-0 flex-1 grid-cols-1 lg:grid-cols-2">
        <section
          id={`${id}-chat`}
          aria-label={t("chat")}
          data-tour="overview-chat"
          onClickCapture={onLink}
          className={cn("relative min-h-0 min-w-0", pane !== "chat" && "max-lg:hidden")}
        >
          {overview.agent_id !== null && overview.conversation_id !== null ? (
            <OverviewChat
              scope={scope}
              conversationId={overview.conversation_id}
              agentId={overview.agent_id}
              guardId={ONGOING}
              onOpen={open}
            />
          ) : openFailed && overview.agent_id !== null ? (
            <ErrorState
              className="m-4"
              description={t("chatFailed")}
              cta={{ label: common("retry"), onClick: reopen }}
            />
          ) : agentsError ? (
            <ErrorState
              className="m-4"
              description={t("agentsFailed")}
              cta={{
                label: common("retry"),
                onClick: () => void client.invalidateQueries({ queryKey: qk.agents.all() }),
              }}
            />
          ) : agentsLoading ? (
            <LoadingState variant="skeleton-list" rows={3} className="p-5" />
          ) : (
            <EmptyState
              className="m-4"
              icon={Bot}
              title={t("noAgentTitle")}
              description={choices.length > 0 ? t("noAgentChoose") : t("noAgentPublish")}
              cta={choices.length > 0 ? undefined : { label: t("goToAgents"), href: ROUTES.AGENTS }}
            />
          )}
        </section>
        <section
          ref={list}
          id={`${id}-tasks`}
          aria-label={t("tasks")}
          data-tour="overview-tasks"
          className={cn(
            "border-border bg-sidebar/40 flex min-h-0 min-w-0 flex-col lg:border-s",
            pane !== "tasks" && "max-lg:hidden",
          )}
        >
          {openedId !== null && (
            <OverviewDetail
              scope={scope}
              conversationId={openedId}
              item={overview.items.find((item) => item.conversation_id === openedId) ?? null}
              groups={overview.groups}
              onMove={(groupId) => move(openedId, groupId)}
              onOpen={open}
              onBack={back}
            />
          )}
          {/* Hidden rather than unmounted: going back keeps the search and the folded groups. */}
          <div className={cn("flex min-h-0 flex-1 flex-col", openedId !== null && "hidden")}>
            <OverviewList overview={overview} followUpActions={followUpActions} onOpen={open} />
          </div>
        </section>
      </div>
    </div>
  );
}
