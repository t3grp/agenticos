import type { DurableTask } from "@/lib/tasks-api";
import type { AgentRun } from "@/types/runs";
import type { AgentMessageThreadRead } from "@/types/agent-messages";

/** Tasks that need the person today: overdue, due today, or waiting on them. */
export function tasksNeedingPerson(tasks: DurableTask[], now = new Date()): DurableTask[] {
  const endOfToday = new Date(now);
  endOfToday.setHours(23, 59, 59, 999);
  return tasks
    .filter((task) => task.status !== "done" && task.status !== "cancelled")
    .filter(
      (task) =>
        task.status === "waiting_for_user" ||
        task.next_actor === "user" ||
        (task.due_at !== null && Date.parse(task.due_at) <= endOfToday.getTime()),
    )
    .toSorted(
      (a, b) =>
        Date.parse(a.due_at ?? "9999-12-31T00:00:00Z") -
        Date.parse(b.due_at ?? "9999-12-31T00:00:00Z"),
    );
}

export function isOverdue(task: DurableTask, now = new Date()): boolean {
  return task.due_at !== null && Date.parse(task.due_at) < now.getTime();
}

const PROBLEM_STATUSES = new Set(["failed", "timed_out", "budget_exceeded", "guardrail_blocked"]);

/** Runs that ended badly in the last day - fresh enough to act on. */
export function problemRuns(runs: AgentRun[], now = new Date()): AgentRun[] {
  const since = now.getTime() - 24 * 60 * 60 * 1000;
  return runs.filter(
    (run) =>
      PROBLEM_STATUSES.has(run.status) &&
      run.started_at !== null &&
      Date.parse(run.started_at) >= since,
  );
}

export function unreadThreads(threads: AgentMessageThreadRead[]): AgentMessageThreadRead[] {
  return threads.filter((thread) => thread.unread);
}
