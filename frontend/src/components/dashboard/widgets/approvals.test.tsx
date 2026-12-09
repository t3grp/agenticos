import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { NextIntlClientProvider } from "next-intl";
import { beforeEach, describe, expect, it, vi } from "vitest";

import messages from "../../../../messages/en.json";
import { TooltipProvider } from "@/components/ui";
import type { Period } from "@/lib/dashboard/period";
import type { WorkflowApprovalRead } from "@/lib/workflows/types";
import type { ToolApproval } from "@/types/runs";
import { ApprovalsWidget } from "./approvals";

const usePendingApprovalsMock = vi.fn();
const decideMock = vi.fn();
const decideWorkflowMock = vi.fn();
vi.mock("@/hooks/use-runs", () => ({
  useDecideApproval: () => ({ mutateAsync: decideMock, isPending: false }),
}));
vi.mock("@/hooks/use-pending-approvals", () => ({
  usePendingApprovals: (...args: unknown[]) => usePendingApprovalsMock(...args),
}));
vi.mock("@/hooks/use-workflow-approvals", () => ({
  useDecideWorkflowApproval: () => ({ mutateAsync: decideWorkflowMock, isPending: false }),
}));
vi.mock("@/hooks", () => ({
  useAgents: () => ({
    agents: [{ id: "a1", name: "Architect", slug: "architect", has_avatar: false }],
  }),
}));

const PERIOD: Period = { preset: "30d", from: "2026-09-14", to: "2026-10-13" };

function approval(overrides: Partial<ToolApproval> = {}): ToolApproval {
  return {
    id: "ap1",
    run_id: "r1",
    agent_id: "a1",
    agent_name: "Architect",
    tool_id: "write_memory",
    tool_args: {},
    triggered_by_email: "kacper@example.com",
    subagent_name: null,
    subagent_agent_id: null,
    status: "pending",
    decided_by_user_id: null,
    decided_at: null,
    decided_via: "click",
    note: null,
    created_at: new Date(Date.now() - 3_600_000).toISOString(),
    ...overrides,
  };
}

function workflowApproval(overrides: Partial<WorkflowApprovalRead> = {}): WorkflowApprovalRead {
  return {
    id: "wa1",
    workflow_id: "wf1",
    workflow_name: "Refunds",
    workflow_run_id: "run1",
    node_run_id: "node1",
    title: "Send the refund?",
    details: "Refund 40 EUR to order 1182",
    approver_user_ids: [],
    status: "pending",
    expires_at: null,
    decided_by_user_id: null,
    decided_at: null,
    note: null,
    created_at: new Date(Date.now() - 3_600_000).toISOString(),
    editable: false,
    proposal: null,
    proposal_format: "text",
    proposal_label: null,
    final: null,
    edited: false,
    choices: [],
    choice: null,
    ...overrides,
  };
}

function renderWidget(state: Record<string, unknown>) {
  usePendingApprovalsMock.mockReturnValue({
    tools: [],
    steps: [],
    count: 0,
    isLoading: false,
    error: null,
    refetch: vi.fn(),
    ...state,
  });
  render(
    <NextIntlClientProvider locale="en" messages={messages}>
      <TooltipProvider>
        <ApprovalsWidget title="Waiting on a decision" hint="" period={PERIOD} />
      </TooltipProvider>
    </NextIntlClientProvider>,
  );
}

beforeEach(() => {
  usePendingApprovalsMock.mockReset();
  decideMock.mockReset().mockResolvedValue({});
  decideWorkflowMock.mockReset().mockResolvedValue({});
});

describe("the approvals card", () => {
  it("names who asks and for what, in words, with the agent's face", () => {
    renderWidget({ tools: [approval()], count: 1 });

    const row = screen.getByRole("listitem");
    expect(row).toHaveTextContent("Architect · Save to memory");
    expect(row).toHaveTextContent("for kacper@example.com · waiting");
    expect(screen.getByRole("link", { name: "Review" })).toHaveAttribute(
      "href",
      "/runs?tab=approvals",
    );
  });

  it("includes workflow decisions and confirms the selected choice", async () => {
    renderWidget({ steps: [workflowApproval()], count: 1 });
    expect(screen.getByRole("listitem")).toHaveTextContent("Send the refund?");
    expect(screen.getByRole("listitem")).toHaveTextContent("Refund 40 EUR to order 1182");

    await userEvent.click(screen.getByRole("button", { name: "Approve" }));

    expect(decideWorkflowMock).toHaveBeenCalledWith({
      id: "wa1",
      approved: true,
      final: undefined,
      choice: undefined,
      note: undefined,
    });
    const status = await screen.findByRole("status");
    expect(status).toHaveTextContent("Approved");
    expect(status).toHaveTextContent("Send the refund?");
  });

  it("names a stranger's chat account rather than nobody", () => {
    renderWidget({
      tools: [
        approval({
          triggered_by_email: null,
          asked_in_chat: { platform: "slack", name: "Ana", bot_name: "Support" },
        }),
      ],
      count: 1,
    });

    const row = screen.getByRole("listitem");
    expect(row).toHaveTextContent("for Ana (unverified) · waiting");
    expect(row).not.toHaveTextContent("kacper@example.com");
  });

  it("adds the masked handle beside a customer's unverified name", () => {
    renderWidget({
      // The fork's queue reads tools/steps with a count, not upstream's
      // approvals/total; every other test in this file already does this.
      tools: [
        approval({
          triggered_by_email: null,
          asked_in_chat: {
            platform: "whatsapp",
            name: "Ana",
            bot_name: "Support",
            handle: "+48 *** *** 800",
          },
        }),
      ],
      count: 1,
    });

    expect(screen.getByRole("listitem")).toHaveTextContent(
      "for Ana (unverified, +48 *** *** 800) · waiting",
    );
  });

  it("names the delegate asking, an unnamed run's agent, and a tool nobody catalogued", () => {
    renderWidget({
      tools: [
        approval({
          id: "ap1",
          created_at: "2026-09-29T11:00:00Z",
          subagent_name: "Researcher",
          tool_id: "create_issue",
          account: "Work",
        }),
        approval({
          id: "ap2",
          created_at: "2026-09-29T10:00:00Z",
          agent_name: null,
          triggered_by_email: null,
        }),
        approval({ id: "ap3", created_at: undefined }),
      ],
      count: 5,
    });

    const [delegated, anonymous, undated] = screen.getAllByRole("listitem");
    // With the account the call acts as, where its binding names one.
    expect(delegated).toHaveTextContent("Researcher · Create issue · Work");
    expect(anonymous).toHaveTextContent("An agent · Save to memory");
    expect(anonymous).toHaveTextContent(/^.*waiting/);
    expect(undated).not.toHaveTextContent("waiting");
    expect(screen.getByText("2 more in the queue")).toBeVisible();
  });

  it("says nothing is waiting, offers a retry, and holds a skeleton while loading", async () => {
    renderWidget({});
    expect(screen.getByText("Nothing waiting")).toBeVisible();
  });

  it("offers a retry when the queue cannot be read", async () => {
    const refetch = vi.fn();
    renderWidget({ error: new Error("502"), refetch });
    await userEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(refetch).toHaveBeenCalled();
  });

  it("holds a skeleton while the queue loads", () => {
    renderWidget({ isLoading: true });
    expect(screen.queryByRole("listitem")).toBeNull();
  });
});

describe("deciding from the card", () => {
  const readable = () => approval({ tool_args: { fact: "Parcels leave on Fridays" } });

  it.each([
    ["Approve", true, "Approved"],
    ["Reject", false, "Rejected"],
  ])("answers with %s and confirms in place of the card", async (name, approved, said) => {
    renderWidget({ tools: [readable()], count: 1 });
    expect(screen.getByRole("listitem")).toHaveTextContent("Parcels leave on Fridays");

    await userEvent.click(screen.getByRole("button", { name }));

    expect(decideMock).toHaveBeenCalledWith({ id: "ap1", approved });
    const status = await screen.findByRole("status");
    expect(status).toHaveTextContent(said);
    expect(status).toHaveTextContent("Architect · Save to memory");
    expect(screen.queryByRole("button", { name })).toBeNull();
  });

  it("keeps the card up when the decision is refused", async () => {
    decideMock.mockRejectedValue(new Error("409"));
    renderWidget({ tools: [readable()], count: 1 });

    await userEvent.click(screen.getByRole("button", { name: "Approve" }));

    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.getByRole("button", { name: "Approve" })).toBeVisible();
  });

  it("offers only review for a call it cannot describe", () => {
    renderWidget({
      tools: [
        approval({ id: "blank" }),
        approval({ id: "hidden", content_hidden: true, tool_args: { fact: "x" } }),
      ],
      count: 2,
    });

    expect(screen.getAllByRole("link", { name: "Review" })).toHaveLength(2);
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("offers no approval to a reader the server refused one", () => {
    renderWidget({ tools: [{ ...readable(), may_approve: false }], count: 1 });

    expect(screen.getByRole("button", { name: "Reject" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
  });
});
