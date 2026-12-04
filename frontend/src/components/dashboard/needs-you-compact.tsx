"use client";

import { ShieldCheck } from "lucide-react";
import { useTranslations } from "next-intl";

import { AnsweredRow, useAnswered } from "@/components/runs/answered-row";
import { StepApprovalRow } from "@/components/runs/workflow-approvals-card";
import { usePendingApprovals } from "@/hooks/use-pending-approvals";
import { useDecideApproval } from "@/hooks/use-runs";
import { useDecideWorkflowApproval } from "@/hooks/use-workflow-approvals";
import { toolLabel } from "@/lib/tool-catalog";
import type { WorkflowApprovalRead } from "@/lib/workflows/types";
import type { ToolApproval } from "@/types/runs";

import { NeedsYouCard } from "./needs-you-card";
import { WidgetEmptyBody, WidgetErrorBody, WidgetSkeleton } from "./widget-states";

const SHOWN = 3;
type PendingItem =
  { kind: "tool"; approval: ToolApproval } | { kind: "step"; approval: WorkflowApprovalRead };

/**
 * The compact "needs you" list. It reads its own data and carries no frame, so
 * any home can hold it. The caller gates it on `approvals:decide`.
 */
export function NeedsYouCompact() {
  const t = useTranslations("dashboard.widgets.approvals");
  const tTools = useTranslations("chat.tools");
  const { tools, steps, count, isLoading, error, refetch } = usePendingApprovals();
  const decideTool = useDecideApproval();
  const decideStep = useDecideWorkflowApproval();
  const { answered, record, dismiss } = useAnswered();

  if (isLoading) return <WidgetSkeleton />;
  if (error) return <WidgetErrorBody onRetry={() => refetch()} />;

  const done = new Set(answered.map((item) => item.id));
  const waiting: PendingItem[] = [
    ...tools.map((approval) => ({ kind: "tool" as const, approval })),
    ...steps.map((approval) => ({ kind: "step" as const, approval })),
  ]
    .filter(({ kind, approval }) => !done.has(`${kind}:${approval.id}`))
    .sort((a, b) => {
      const time = (item: PendingItem) => {
        const value = item.approval.created_at;
        return value ? Date.parse(value) || 0 : 0;
      };
      return time(b) - time(a);
    })
    .slice(0, SHOWN);
  if (waiting.length + answered.length === 0) {
    return (
      <WidgetEmptyBody
        icon={ShieldCheck}
        title={t("empty.title")}
        description={t("empty.description")}
      />
    );
  }

  return (
    <div className="flex h-full flex-col justify-between gap-2">
      <ul className="space-y-2">
        {answered.map((item) => (
          <AnsweredRow key={item.id} item={item} onGone={dismiss} />
        ))}
        {waiting.map((item) =>
          item.kind === "tool" ? (
            <NeedsYouCard
              key={`tool:${item.approval.id}`}
              approval={item.approval}
              deciding={decideTool.isPending}
              onDecide={(approved) =>
                void decideTool.mutateAsync({ id: item.approval.id, approved }).then(
                  () =>
                    record({
                      id: `tool:${item.approval.id}`,
                      title: `${item.approval.subagent_name ?? item.approval.agent_name ?? t("someAgent")} · ${toolLabel(item.approval.tool_id, tTools)}`,
                      approved,
                    }),
                  // The hook toasts a refusal, and the card stays up.
                  () => undefined,
                )
              }
            />
          ) : (
            <li
              key={`step:${item.approval.id}`}
              className="bg-card overflow-hidden rounded-lg border"
            >
              <StepApprovalRow
                approval={item.approval}
                deciding={decideStep.isPending}
                className="!p-2.5"
                onDecide={(approved, final, choice, note) =>
                  void decideStep
                    .mutateAsync({
                      id: item.approval.id,
                      approved,
                      final,
                      choice,
                      note,
                    })
                    .then(
                      () =>
                        record({
                          id: `step:${item.approval.id}`,
                          title: item.approval.title,
                          approved,
                        }),
                      () => undefined,
                    )
                }
              />
            </li>
          ),
        )}
      </ul>
      {count > waiting.length ? (
        <p className="text-muted-foreground text-xs">
          {t("more", { count: count - waiting.length })}
        </p>
      ) : null}
    </div>
  );
}
