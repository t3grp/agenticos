"use client";

import { useQueryClient } from "@tanstack/react-query";
import { Bot, ShipWheel } from "lucide-react";
import { useTranslations } from "next-intl";
import { useId, useRef, useState, type MouseEvent } from "react";

import { isRunnable } from "@/components/chat/agent-picker";
import { PageHeader } from "@/components/dashboard/page-header";
import { ONGOING, OPENED } from "@/components/overview/chat-guards";
import { OverviewChat } from "@/components/overview/overview-chat";
import { OverviewDetail } from "@/components/overview/overview-detail";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { NativeSelect } from "@/components/ui/native-select";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useAgents } from "@/hooks/use-agents";
import { useCaptainEnabled, useOrganizationList } from "@/hooks/use-organizations";
import { useOverview } from "@/hooks/use-overview";
import { usePermissions } from "@/hooks/use-permissions";
import { useUrlOverlay } from "@/hooks/use-url-state";
import { ROUTES } from "@/lib/constants";
import { crewDigest } from "@/lib/captain-crew";
import { linkedChat } from "@/lib/overview-list";
import { SAFE_AREA_CLEARANCE } from "@/lib/page-clearance";
import { qk } from "@/lib/query-keys";
import { cn } from "@/lib/utils";
import { useOrgStore } from "@/stores/org-store";
import { useUnsavedChangesStore } from "@/stores/unsaved-changes-store";
import { Perm } from "@/types/permissions";

import { CaptainCrew } from "./captain-crew";
import { CaptainNeeds } from "./captain-needs";

type Pane = "captain" | "crew";

/**
 * Captain: one ongoing conversation with the person's agent, the decisions
 * waiting on them, and the crew tree beside it. It recomposes the Overview
 * chat and list rather than replacing them - Overview, Today and Chat stay
 * where they are - and an organization opts in before the entry appears.
 * Crew work is proposed in the conversation and started only on the
 * person's word; approvals are decided inline, never for them.
 */
export function CaptainPage() {
  const t = useTranslations("captain");
  const enabled = useCaptainEnabled();
  const { data: orgs, isLoading } = useOrganizationList();
  const organizationId = useOrgStore((state) => state.activeOrgId);
  const { can } = usePermissions();
  if (isLoading && !orgs) return <LoadingState variant="skeleton-list" rows={6} className="p-5" />;
  if (!enabled)
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        <PageHeader
          className="border-border border-b px-4 py-3 sm:px-6"
          title={t("title")}
          description={t("description")}
        />
        <EmptyState
          className="m-5"
          icon={ShipWheel}
          title={t("offTitle")}
          description={t("offDescription")}
          cta={
            can(Perm.orgSettings) && organizationId !== null
              ? { label: t("offSettings"), href: `/orgs/${organizationId}/members` }
              : undefined
          }
        />
      </div>
    );
  return <CaptainSurface />;
}

function CaptainSurface() {
  const t = useTranslations("captain");
  const tOverview = useTranslations("overview");
  const common = useTranslations("common");
  const { scope, overview, error, retry, openFailed, reopen, chooseAgent, choosingAgent, move } =
    useOverview();
  const { agents, isLoading: agentsLoading, error: agentsError } = useAgents();
  const client = useQueryClient();
  const leave = useUnsavedChangesStore((state) => state.leave);
  const [param, address] = useUrlOverlay("chat");
  const [pane, setPane] = useState<Pane>(param === null ? "captain" : "crew");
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
  const openedId =
    param !== null && owner?.scope === scope && param !== overview.conversation_id ? param : null;
  const digest = crewDigest(overview);
  const choices = agents.filter((agent) => isRunnable(agent) && agent.status === "published");
  const show = (chatId: string) => {
    if (chatId === overview.conversation_id) return setPane("captain");
    if (!overview.items.some((item) => item.conversation_id === chatId)) retry();
    address.open(chatId);
    setPane("crew");
  };
  const open = (chatId: string) => leave(() => show(chatId), [OPENED]);
  const back = () =>
    leave(() => {
      const chatId = openedId;
      address.close();
      requestAnimationFrame(() => {
        const row = [
          ...(list.current?.querySelectorAll<HTMLElement>("[data-captain-thread]") ?? []),
        ].find((candidate) => candidate.dataset.captainThread === chatId);
        (row ?? list.current?.querySelector<HTMLElement>("[data-captain-crew]"))?.focus();
      });
    }, [OPENED]);
  const onLink = (event: MouseEvent) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)
      return;
    const anchor = (event.target as Element).closest("a");
    const chatId = linkedChat(anchor?.getAttribute("href") ?? null, window.location.origin);
    if (chatId === null || chatId === overview.conversation_id) return;
    event.preventDefault();
    event.stopPropagation();
    open(chatId);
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
              aria-label={tOverview("agent")}
              data-tour="captain-agent"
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
                  {tOverview("chooseAgent")}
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
          <TabsTrigger value="captain" aria-controls={`${id}-captain`} className="flex-1">
            {t("title")}
          </TabsTrigger>
          <TabsTrigger value="crew" aria-controls={`${id}-crew`} className="flex-1 gap-2">
            {t("crew")}
            {digest.needs > 0 && <Badge variant="warning">{digest.needs}</Badge>}
          </TabsTrigger>
        </TabsList>
      </Tabs>
      <div className="grid min-h-0 flex-1 grid-cols-1 lg:grid-cols-2">
        <section
          id={`${id}-captain`}
          aria-label={t("title")}
          data-tour="captain-chat"
          onClickCapture={onLink}
          className={cn(
            "relative flex min-h-0 min-w-0 flex-col",
            pane !== "captain" && "max-lg:hidden",
          )}
        >
          <CaptainNeeds onOpen={open} />
          <div className="relative min-h-0 flex-1">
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
                description={tOverview("chatFailed")}
                cta={{ label: common("retry"), onClick: reopen }}
              />
            ) : agentsError ? (
              <ErrorState
                className="m-4"
                description={tOverview("agentsFailed")}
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
                title={tOverview("noAgentTitle")}
                description={
                  choices.length > 0 ? tOverview("noAgentChoose") : tOverview("noAgentPublish")
                }
                cta={
                  choices.length > 0
                    ? undefined
                    : { label: tOverview("goToAgents"), href: ROUTES.AGENTS }
                }
              />
            )}
          </div>
        </section>
        <section
          ref={list}
          id={`${id}-crew`}
          aria-label={t("crew")}
          data-tour="captain-crew"
          className={cn(
            "border-border bg-sidebar/40 flex min-h-0 min-w-0 flex-col lg:border-s",
            pane !== "crew" && "max-lg:hidden",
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
          {/* Hidden rather than unmounted: going back keeps the search. */}
          <div className={cn("flex min-h-0 flex-1 flex-col", openedId !== null && "hidden")}>
            <CaptainCrew overview={overview} onOpen={open} />
          </div>
        </section>
      </div>
    </div>
  );
}
