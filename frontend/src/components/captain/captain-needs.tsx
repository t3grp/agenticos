"use client";

import { useTranslations } from "next-intl";

import { ApprovalsWaiting } from "@/components/inbox/approvals-waiting";
import { useAnswered } from "@/components/runs/answered-row";
import { usePendingApprovals } from "@/hooks/use-pending-approvals";
import { useWaitingChatQuestions } from "@/hooks/use-waiting-chat-questions";
import { useWaitingWorkflowQuestions } from "@/hooks/use-waiting-workflow-questions";

/**
 * Everything waiting on the person's decision, in one card: tool and workflow
 * approvals decided here with their arguments shown (the Inbox cards, reused),
 * and questions that open their thread beside the Captain. Nothing here is
 * ever decided for them; a decision is the person's click, audited as before.
 */
export function CaptainNeeds({ onOpen }: { onOpen: (conversationId: string) => void }) {
  const t = useTranslations("captain");
  const pending = usePendingApprovals();
  const questions = useWaitingChatQuestions();
  const workflowQuestions = useWaitingWorkflowQuestions();
  const { answered, record, dismiss } = useAnswered();
  const waiting = pending.count + questions.count + workflowQuestions.count;
  if (waiting === 0 && answered.length === 0) return null;
  const rows = [...new Map(questions.items.map((item) => [item.run_id, item])).values()];

  return (
    <section
      aria-label={t("needsTitle", { count: waiting })}
      className="border-border bg-card mx-4 mt-4 max-h-72 shrink-0 overflow-y-auto rounded-xl border"
    >
      <h2 className="px-4 pt-3 text-sm font-semibold">{t("needsTitle", { count: waiting })}</h2>
      <ApprovalsWaiting
        tools={pending.tools}
        steps={pending.steps}
        answered={answered}
        record={record}
        dismiss={dismiss}
        decidesAll={pending.decidesAll}
      />
      {rows.length > 0 && (
        <ul className="space-y-1 px-3 py-2">
          {rows.map((question) => (
            <li key={question.run_id}>
              <button
                type="button"
                onClick={() => onOpen(question.conversation_id)}
                className="hover:bg-muted/50 focus-visible:ring-ring flex w-full items-center gap-2 rounded-lg px-2 py-2 text-start text-sm focus-visible:ring-2 focus-visible:outline-none"
              >
                <span className="min-w-0 flex-1 truncate">
                  {question.conversation_title ?? t("untitled")}
                </span>
                <span className="text-primary shrink-0 font-medium">{t("answer")}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {workflowQuestions.count > 0 && (
        <p className="text-muted-foreground px-4 pb-3 text-sm">
          {t("workflowQuestions", { count: workflowQuestions.count })}
        </p>
      )}
    </section>
  );
}
