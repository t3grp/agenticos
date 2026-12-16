"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import { useRouter } from "@/lib/locale-navigation";
import { useQueries } from "@tanstack/react-query";
import { Check, Send } from "lucide-react";
import { useFormatter, useTranslations } from "next-intl";

import { ErrorState, LoadingState } from "@/components/states";
import { PageHeader } from "@/components/dashboard/page-header";
import { Badge, Button, ListCard, ListCardEmpty, Textarea } from "@/components/ui";
import { useAgentMessageThreads } from "@/hooks/use-agent-messages";
import { useDurableTasks } from "@/hooks/use-durable-tasks";
import { usePendingApprovals } from "@/hooks/use-pending-approvals";
import { usePermissions } from "@/hooks/use-permissions";
import { useRuns } from "@/hooks/use-runs";
import { useSuggestions } from "@/hooks/use-suggestions";
import { useTenantId } from "@/hooks/use-organizations";
import { useWaitingChatQuestions } from "@/hooks/use-waiting-chat-questions";
import { useWaitingWorkflowQuestions } from "@/hooks/use-waiting-workflow-questions";
import { ROUTES } from "@/lib/constants";
import { qk } from "@/lib/query-keys";
import { listDurableTasks, type DurableTask } from "@/lib/tasks-api";
import { isOverdue, problemRuns, tasksNeedingPerson, unreadThreads } from "@/lib/today-feed";
import { useAgenticOSAskStore } from "@/stores/agenticos-ask-store";
import { useAuthStore } from "@/stores/auth-store";
import { Perm } from "@/types/permissions";

type Item = {
  id: string;
  kind: "approval" | "question" | "task" | "failure" | "message" | "suggestion";
  title: string;
  meta?: string;
  badge?: string;
  href: string;
  context: string;
  task?: DurableTask;
  canComplete?: boolean;
};

/**
 * Today: left feed of everything needing the person, centre review card,
 * right chat pane with the selected item attached as context. Approvals and
 * questions keep their decision surface in Inbox, where arguments are shown.
 * Each source is gated on its own permission and degrades alone.
 */
export function TodayPage() {
  const t = useTranslations("today");
  const common = useTranslations("common");
  const format = useFormatter();
  const router = useRouter();
  const ask = useAgenticOSAskStore((state) => state.ask);
  const permissions = usePermissions();
  const can = (perm: (typeof Perm)[keyof typeof Perm]) =>
    permissions.isLoaded && permissions.can(perm);
  const userId = useAuthStore((state) => state.user?.id);
  const tenant = useTenantId();
  const scope = `${userId ?? "-"}:${tenant ?? "-"}`;

  const pending = usePendingApprovals();
  const suggested = useSuggestions();
  const questions = useWaitingChatQuestions();
  const workflowQuestions = useWaitingWorkflowQuestions();
  const threads = useAgentMessageThreads(0, 50);
  const [since] = useState(() => {
    const start = new Date(Date.now() - 24 * 60 * 60 * 1000);
    start.setSeconds(0, 0);
    return start.toISOString();
  });
  const runs = useRuns(undefined, {
    enabled: can(Perm.runsView),
    startedFrom: since,
    statuses: ["failed", "timed_out", "budget_exceeded", "guardrail_blocked"],
  });
  const { boards, update } = useDurableTasks();
  const boardList = can(Perm.tablesView) ? (boards.data ?? []) : [];
  const taskReads = useQueries({
    queries: boardList.map((board) => ({
      queryKey: qk.durableTasks.records(scope, board.table_id, 0),
      queryFn: ({ signal }: { signal: AbortSignal }) => listDurableTasks(board.table_id, 0, signal),
    })),
  });
  const editableBoards = new Set(boardList.filter((b) => b.can_edit).map((b) => b.table_id));
  const allTasks = taskReads.flatMap((read) => read.data?.items ?? []);
  const mine = allTasks.filter(
    (task) => task.assignee_user_id === null || task.assignee_user_id === userId,
  );
  const tasks = tasksNeedingPerson(mine);
  const failures = can(Perm.runsView) ? problemRuns(runs.runs) : [];
  const unread = can(Perm.agentsRun) ? unreadThreads(threads.threads) : [];
  const waiting = questions.count + workflowQuestions.count;

  const items = useMemo<Item[]>(() => {
    const list: Item[] = [];
    if (pending.count > 0)
      list.push({
        id: "approvals",
        kind: "approval",
        title: t("approvalsWaiting", { count: pending.count }),
        href: ROUTES.INBOX,
        context: t("discussApprovals", { count: pending.count }),
      });
    if (waiting > 0)
      list.push({
        id: "questions",
        kind: "question",
        title: t("questionsWaiting", { count: waiting }),
        href: ROUTES.INBOX,
        context: t("discussQuestions", { count: waiting }),
      });
    for (const task of tasks)
      list.push({
        id: `task-${task.id}`,
        kind: "task",
        title: task.title,
        meta: task.due_at
          ? format.dateTime(new Date(task.due_at), { dateStyle: "medium", timeStyle: "short" })
          : (task.description ?? undefined),
        badge: isOverdue(task) ? t("overdue") : undefined,
        href: ROUTES.WORK,
        context: t("discussTask", {
          title: task.title,
          id: task.id,
          detail: task.description ?? "",
        }),
        task,
        canComplete: editableBoards.has(task.table_id),
      });
    for (const run of failures)
      list.push({
        id: `run-${run.id}`,
        kind: "failure",
        title: run.preview ?? t("runFailed"),
        meta: run.error ?? undefined,
        badge: t(`status.${run.status}`),
        href: ROUTES.RUNS,
        context: t("discussRun", {
          title: run.preview ?? run.id,
          id: run.id,
          detail: run.error ?? "",
        }),
      });
    for (const thread of unread)
      list.push({
        id: `thread-${thread.id}`,
        kind: "message",
        title: `${thread.agent_a.name} ↔ ${thread.agent_b.name}`,
        meta: thread.last_message?.body ?? undefined,
        href: ROUTES.AGENT_MESSAGES,
        context: t("discussThread", {
          title: `${thread.agent_a.name} / ${thread.agent_b.name}`,
          id: thread.id,
        }),
      });
    if (suggested.suggestions.length > 0)
      list.push({
        id: "suggestions",
        kind: "suggestion",
        title: t("suggestionsWaiting", { count: suggested.suggestions.length }),
        href: ROUTES.INBOX,
        context: t("discussSuggestions", { count: suggested.suggestions.length }),
      });
    return list;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pending.count, waiting, tasks, failures, unread, suggested.suggestions.length]);

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selected = items.find((item) => item.id === selectedId) ?? items[0] ?? null;
  const [draft, setDraft] = useState("");

  const isLoading =
    pending.isLoading ||
    suggested.isLoading ||
    questions.isLoading ||
    workflowQuestions.isLoading ||
    (can(Perm.agentsRun) && threads.isLoading) ||
    (can(Perm.runsView) && runs.isLoading) ||
    (can(Perm.tablesView) && (boards.isLoading || taskReads.some((read) => read.isLoading)));
  const sourceErrors = [
    pending.error,
    suggested.error,
    questions.error,
    workflowQuestions.error,
    can(Perm.agentsRun) ? threads.error : null,
    can(Perm.runsView) ? runs.error : null,
    can(Perm.tablesView) ? boards.error : null,
    ...taskReads.map((read) => read.error),
  ].filter(Boolean);

  const send = () => {
    if (!selected) return;
    ask(draft.trim() ? `${selected.context}\n\n${draft.trim()}` : selected.context);
    router.push(ROUTES.CHAT);
  };

  if (isLoading) return <LoadingState variant="skeleton-list" rows={4} className="p-5" />;

  return (
    <div className="flex min-h-0 flex-1 flex-col space-y-4">
      <PageHeader title={t("title")} description={t("description", { count: items.length })} />
      {sourceErrors.length > 0 && items.length === 0 ? (
        <ErrorState
          className="m-5"
          description={t("failed")}
          cta={{ label: common("retry"), onClick: () => window.location.reload() }}
        />
      ) : items.length === 0 ? (
        <ListCard fill namedByPage title={t("title")}>
          <ListCardEmpty icon={Check} title={t("emptyTitle")} description={t("emptyDescription")} />
        </ListCard>
      ) : (
        <div className="grid min-h-0 flex-1 gap-4 lg:grid-cols-[minmax(16rem,22rem)_1fr_minmax(16rem,24rem)]">
          <ListCard title={t("feed")} className="min-h-0 overflow-y-auto">
            <ul className="divide-y py-2">
              {items.map((item) => (
                <li key={item.id}>
                  <button
                    type="button"
                    onClick={() => setSelectedId(item.id)}
                    aria-current={selected?.id === item.id}
                    className={`w-full px-4 py-3 text-left sm:px-5 ${selected?.id === item.id ? "bg-muted/60" : "hover:bg-muted/40"}`}
                  >
                    <span className="flex items-center gap-2">
                      <span className="min-w-0 flex-1 truncate text-sm font-medium">
                        {item.title}
                      </span>
                      {item.badge && <Badge variant="secondary">{item.badge}</Badge>}
                    </span>
                    {item.meta && (
                      <span className="text-muted-foreground mt-0.5 block truncate text-sm">
                        {item.meta}
                      </span>
                    )}
                  </button>
                </li>
              ))}
            </ul>
          </ListCard>

          <ListCard title={t("review")} className="min-h-0 overflow-y-auto">
            {selected && (
              <div className="space-y-4 p-4 sm:p-5">
                <div>
                  <h2 className="text-base font-semibold">{selected.title}</h2>
                  {selected.meta && (
                    <p className="text-muted-foreground mt-1 text-sm">{selected.meta}</p>
                  )}
                  {selected.badge && (
                    <Badge variant="secondary" className="mt-2">
                      {selected.badge}
                    </Badge>
                  )}
                </div>
                <div className="flex flex-wrap gap-2">
                  {selected.task && selected.canComplete && (
                    <Button
                      size="sm"
                      disabled={update.isPending}
                      onClick={() => update.mutate({ task: selected.task!, status: "done" })}
                    >
                      <Check className="size-4" aria-hidden />
                      {t("complete")}
                    </Button>
                  )}
                  <Button asChild size="sm" variant="outline">
                    <Link href={selected.href}>{t("open")}</Link>
                  </Button>
                </div>
              </div>
            )}
          </ListCard>

          <ListCard title={t("chat")} className="flex min-h-0 flex-col">
            <div className="flex flex-1 flex-col gap-3 p-4 sm:p-5">
              {selected && (
                <Badge variant="secondary" className="w-fit max-w-full truncate">
                  {selected.title}
                </Badge>
              )}
              <p className="text-muted-foreground text-sm">{t("chatHint")}</p>
              <Textarea
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                placeholder={t("chatPlaceholder")}
                aria-label={t("chatPlaceholder")}
                className="min-h-24 flex-1"
              />
              <Button onClick={send} disabled={!selected}>
                <Send className="size-4" aria-hidden />
                {t("discuss")}
              </Button>
            </div>
          </ListCard>
        </div>
      )}
    </div>
  );
}
