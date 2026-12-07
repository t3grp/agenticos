import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApprovalsWaiting } from "./approvals-waiting";
import type { ToolApproval } from "@/types/runs";

/**
 * The approvals section on its own: nothing when nothing waits, and the way
 * to the run only for a reader who decides the whole queue.
 */

const push = vi.hoisted(() => vi.fn());
const decideTool = vi.hoisted(() => vi.fn());
const decideStep = vi.hoisted(() => vi.fn());

vi.mock("@/hooks/use-runs", () => ({
  useDecideApproval: () => ({ mutateAsync: decideTool, isPending: false }),
}));
vi.mock("@/hooks/use-workflow-approvals", () => ({
  useDecideWorkflowApproval: () => ({ mutateAsync: decideStep, isPending: false }),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
  usePathname: () => "/inbox",
}));
vi.mock("@/components/dashboard/agent-face", () => ({ AgentFace: () => null }));
vi.mock("@/components/runs/approval-delegate", () => ({ ApprovalDelegate: () => null }));

function tool(overrides: Partial<ToolApproval> = {}): ToolApproval {
  return {
    id: "t1",
    run_id: "run-1",
    agent_id: "agent-1",
    agent_name: "Support",
    subagent_name: null,
    subagent_agent_id: null,
    tool_id: "send_email",
    tool_args: { subject: "Confirm the delivery date" },
    capability_tool_id: null,
    context: null,
    content_hidden: false,
    status: "pending",
    decided_by_user_id: null,
    decided_at: null,
    decided_via: "click",
    note: null,
    created_at: "2026-10-23T06:00:00Z",
    ...overrides,
  };
}

beforeEach(() => {
  push.mockReset();
  decideTool.mockReset();
  decideStep.mockReset();
});

describe("ApprovalsWaiting", () => {
  it("renders nothing when nothing waits", () => {
    const { container } = render(
      <ApprovalsWaiting
        tools={[]}
        steps={[]}
        answered={[]}
        record={vi.fn()}
        dismiss={vi.fn()}
        decidesAll
      />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("opens the run from a tool approval when the reader decides all", async () => {
    render(
      <ApprovalsWaiting
        tools={[tool()]}
        steps={[]}
        answered={[]}
        record={vi.fn()}
        dismiss={vi.fn()}
        decidesAll
      />,
    );

    expect(screen.getByRole("link", { name: "Open approvals" })).toHaveAttribute(
      "href",
      "/runs?tab=approvals",
    );
    await userEvent.click(screen.getByRole("button", { name: "Open the run" }));
    expect(push).toHaveBeenCalledWith("/runs?tab=approvals&run=run-1");
  });

  it("offers no way to open the run when the reader decides only their own", () => {
    render(
      <ApprovalsWaiting
        tools={[tool()]}
        steps={[]}
        answered={[]}
        record={vi.fn()}
        dismiss={vi.fn()}
        decidesAll={false}
      />,
    );

    expect(screen.queryByRole("link", { name: "Open approvals" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Open the run" })).toBeNull();
  });
});
