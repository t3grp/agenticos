"use client";

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { NextIntlClientProvider } from "next-intl";
import { beforeEach, describe, expect, it, vi } from "vitest";

import messages from "../../../messages/en.json";
import type { WorkflowApprovalRead } from "@/lib/workflows/types";
import { NeedsYouCompact } from "./needs-you-compact";

const usePendingApprovalsMock = vi.fn();
const decideToolMock = vi.fn();
const decideWorkflowMock = vi.fn();
const recordMock = vi.fn();
const dismissMock = vi.fn();

vi.mock("@/hooks/use-pending-approvals", () => ({
  usePendingApprovals: () => usePendingApprovalsMock(),
}));
vi.mock("@/hooks/use-runs", () => ({
  useDecideApproval: () => ({ mutateAsync: decideToolMock, isPending: false }),
}));
vi.mock("@/hooks/use-workflow-approvals", () => ({
  useDecideWorkflowApproval: () => ({ mutateAsync: decideWorkflowMock, isPending: false }),
}));
vi.mock("@/components/runs/answered-row", () => ({
  AnsweredRow: () => null,
  useAnswered: () => ({ answered: [], record: recordMock, dismiss: dismissMock }),
}));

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
    created_at: new Date().toISOString(),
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

beforeEach(() => {
  usePendingApprovalsMock.mockReset().mockReturnValue({
    tools: [],
    steps: [workflowApproval()],
    count: 1,
    isLoading: false,
    error: null,
    refetch: vi.fn(),
  });
  decideToolMock.mockReset().mockResolvedValue({});
  decideWorkflowMock.mockReset().mockRejectedValue(new Error("409"));
  recordMock.mockReset();
  dismissMock.mockReset();
});

describe("NeedsYouCompact", () => {
  it("keeps a workflow decision visible when its answer is refused", async () => {
    const user = userEvent.setup();

    render(
      <NextIntlClientProvider locale="en" messages={messages}>
        <NeedsYouCompact />
      </NextIntlClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: "Approve" }));

    await waitFor(() =>
      expect(decideWorkflowMock).toHaveBeenCalledWith({
        id: "wa1",
        approved: true,
        final: undefined,
        choice: undefined,
        note: undefined,
      }),
    );

    expect(screen.getByRole("listitem")).toHaveTextContent("Send the refund?");
    expect(recordMock).not.toHaveBeenCalled();
  });
});
