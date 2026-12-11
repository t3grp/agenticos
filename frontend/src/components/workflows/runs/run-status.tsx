import { useTranslations } from "next-intl";

import { Badge } from "@/components/ui";
import { StatusOrb, type OrbState } from "@/components/ui/status-orb";
import type { NodeRunStatus, WorkflowRunStatus } from "@/lib/workflows/types";

/**
 * A run's and a step's status as an orb beside quiet text - the console's
 * status idiom (`AgentStatusBadge`, `RunStatusBadge`), in the platform's status
 * tones. A pause a person has to act on is a warning, not a failure.
 */
export const RUN_DOT: Record<WorkflowRunStatus, string> = {
  queued: "bg-muted-foreground/50",
  running: "bg-brand",
  waiting_approval: "bg-warning",
  waiting_for_user: "bg-warning",
  waiting_retry: "bg-warning",
  needs_attention: "bg-warning",
  budget_exceeded: "bg-warning",
  failed: "bg-destructive",
  cancelled: "bg-muted-foreground/50",
  succeeded: "bg-success",
};

export const NODE_DOT: Record<NodeRunStatus, string> = {
  pending: "bg-muted-foreground/50",
  running: "bg-brand",
  waiting: "bg-warning",
  needs_attention: "bg-warning",
  succeeded: "bg-success",
  failed: "bg-destructive",
  skipped: "bg-muted-foreground/30",
  cancelled: "bg-muted-foreground/50",
};

const RUN_ORB: Record<WorkflowRunStatus, OrbState> = {
  queued: "idle",
  running: "working",
  waiting_approval: "waiting",
  waiting_for_user: "waiting",
  waiting_retry: "waiting",
  needs_attention: "waiting",
  budget_exceeded: "idle",
  failed: "failed",
  cancelled: "idle",
  succeeded: "done",
};

const NODE_ORB: Record<NodeRunStatus, OrbState> = {
  pending: "idle",
  running: "working",
  waiting: "waiting",
  needs_attention: "waiting",
  succeeded: "done",
  failed: "failed",
  skipped: "idle",
  cancelled: "idle",
};

export function WorkflowRunStatusBadge({ status }: { status: WorkflowRunStatus }) {
  const t = useTranslations("pages.workflows.runStatus");
  return (
    <Badge variant="outline" className="text-muted-foreground">
      <StatusOrb state={RUN_ORB[status]} className={RUN_DOT[status]} />
      {t(status)}
    </Badge>
  );
}

/** A step's status; a step switched off in the run's graph reads so, whatever its row says. */
export function NodeRunStatusLabel({
  status,
  switchedOff = false,
  standIn = null,
}: {
  status: NodeRunStatus;
  switchedOff?: boolean;
  /** A step that stood in for a real try reads so, never as running; one that failed still reads failed. */
  standIn?: "reused" | "pinned" | null;
}) {
  const t = useTranslations("pages.workflows.nodeStatus");
  const stoodIn = standIn !== null && (status === "running" || status === "succeeded");
  return (
    <span className="text-muted-foreground inline-flex items-center gap-1.5 text-xs">
      <StatusOrb
        state={switchedOff ? "idle" : stoodIn ? "done" : NODE_ORB[status]}
        className={switchedOff ? NODE_DOT.skipped : stoodIn ? NODE_DOT.succeeded : NODE_DOT[status]}
      />
      {switchedOff ? t("switchedOff") : stoodIn ? t(standIn) : t(status)}
    </span>
  );
}
