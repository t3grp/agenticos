import { describe, expect, it } from "vitest";

import { problemRuns, tasksNeedingPerson, unreadThreads } from "./today-feed";
import type { DurableTask } from "./tasks-api";
import type { AgentRun } from "@/types/runs";
import type { AgentMessageThreadRead } from "@/types/agent-messages";

const now = new Date("2026-12-16T09:00:00Z");
const task = (over: Partial<DurableTask>): DurableTask =>
  ({
    id: "t1",
    title: "Task",
    status: "planned",
    next_actor: "agent",
    due_at: null,
    created_at: "2026-12-15T00:00:00Z",
    ...over,
  }) as DurableTask;

describe("today feed", () => {
  it("keeps overdue, due-today and waiting tasks, drops done and future", () => {
    const items = tasksNeedingPerson(
      [
        task({ id: "overdue", due_at: "2026-12-15T00:00:00Z" }),
        task({ id: "today", due_at: "2026-12-16T20:00:00Z" }),
        task({ id: "waiting", status: "waiting_for_user" }),
        task({ id: "done", status: "done", due_at: "2026-12-15T00:00:00Z" }),
        task({ id: "future", due_at: "2026-12-20T00:00:00Z" }),
      ],
      now,
    );
    expect(items.map((item) => item.id)).toEqual(["overdue", "today", "waiting"]);
  });

  it("keeps only fresh problem runs", () => {
    const run = (over: Partial<AgentRun>) =>
      ({ id: "r1", status: "failed", started_at: "2026-12-16T08:00:00Z", ...over }) as AgentRun;
    const items = problemRuns(
      [
        run({ id: "fresh" }),
        run({ id: "old", started_at: "2026-12-14T08:00:00Z" }),
        run({ id: "ok", status: "completed" }),
      ],
      now,
    );
    expect(items.map((item) => item.id)).toEqual(["fresh"]);
  });

  it("keeps unread threads", () => {
    const thread = (over: Partial<AgentMessageThreadRead>) =>
      ({ id: "m1", unread: true, ...over }) as AgentMessageThreadRead;
    expect(unreadThreads([thread({}), thread({ id: "m2", unread: false })])).toHaveLength(1);
  });
});
