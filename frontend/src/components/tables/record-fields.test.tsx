import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useTableViewStore } from "@/stores";
import type { ColumnDef, RecordRead } from "@/types/tables";
import { RecordFieldList, useRecordEditing, type RecordEditing } from "./record-fields";

const mutation = vi.hoisted(() => ({
  commit: vi.fn(),
  fetchRecord: vi.fn(),
  readForComparison: vi.fn(),
  cellProblem: vi.fn((): string | null => null),
  isRevisionConflict: vi.fn(() => false),
  isRecordGone: vi.fn(() => false),
}));

vi.mock("@/hooks/use-record-mutation", () => ({
  useRecordMutation: () => mutation,
  cellProblem: mutation.cellProblem,
  isRevisionConflict: mutation.isRevisionConflict,
  isRecordGone: mutation.isRecordGone,
}));
vi.mock("sonner", () => ({ toast: { error: vi.fn() } }));
vi.mock("./directives/directive-fences", () => ({
  TableDirectiveFences: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock("./directives/agent-draft", async () => {
  const { createContext } = await import("react");
  return {
    RecordDraftTarget: createContext<{
      accept: (columnId: string, value: string, runId: string) => void;
    } | null>(null),
  };
});
vi.mock("./document-properties", () => ({
  DocumentProperties: () => <div>document properties</div>,
  RecordMetaRows: () => <div>meta rows</div>,
}));
vi.mock("./record-conflict-now", () => ({
  RecordConflictNow: () => <div>current value</div>,
}));
vi.mock("./record-cell-editor", async () => {
  const { useContext } = await import("react");
  const { RecordDraftTarget } = await import("./directives/agent-draft");
  return {
    RecordCellEditor: ({
      column,
      value,
      onChange,
    }: {
      column: ColumnDef;
      value: unknown;
      onChange: (next: string) => void;
    }) => {
      const draft = useContext(RecordDraftTarget);
      return (
        <div>
          <span>{`${column.id}:${String(value)}`}</span>
          <button type="button" onClick={() => onChange("typed")}>
            {`edit ${column.id}`}
          </button>
          <button type="button" onClick={() => draft?.accept(column.id, "drafted", "run-9")}>
            {`accept draft ${column.id}`}
          </button>
        </div>
      );
    },
  };
});

const column: ColumnDef = {
  id: "c1",
  label: "Name",
  type: "text",
  nullable: true,
  default: null,
  options: [],
  archived: false,
};

const record: RecordRead = {
  id: "r1",
  table_id: "t1",
  external_id: null,
  schema_version: 1,
  values: { c1: "Ada" },
  revision: 1,
  created_at: "2026-09-23T00:00:00Z",
};

beforeEach(() => {
  vi.clearAllMocks();
  mutation.cellProblem.mockReturnValue(null);
  mutation.isRevisionConflict.mockReturnValue(false);
  mutation.isRecordGone.mockReturnValue(false);
  useTableViewStore.getState().reset();
});

describe("RecordFieldList conflicts", () => {
  function editing(overrides: Partial<RecordEditing> = {}): RecordEditing {
    return {
      comparison: record,
      conflicts: {
        r1: {
          c1: {
            recordId: "r1",
            pendingValues: { c1: "Grace" },
            fieldId: "c1",
            draftedByRunId: "run-7",
          },
        },
      },
      refused: {},
      commitField: vi.fn(),
      reloadAndReapply: vi.fn(async () => {}),
      discardConflict: vi.fn(async () => {}),
      ...overrides,
    };
  }

  it("offers reload-and-reapply with the pending value and its draft credit, and discard", async () => {
    const edit = editing();
    render(
      <RecordFieldList tableId="t1" columns={[column]} record={record} canEdit editing={edit} />,
    );

    expect(screen.getByText("c1:Grace")).toBeTruthy();
    expect(screen.getByText(/Someone else changed this field/)).toBeTruthy();
    expect(screen.getByText("current value")).toBeTruthy();

    await userEvent.click(screen.getByRole("button", { name: "Reload and reapply" }));
    expect(edit.reloadAndReapply).toHaveBeenCalledWith(record, "c1", "Grace", "run-7");

    await userEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(edit.discardConflict).toHaveBeenCalledWith(record, "c1");
  });

  it("an accepted agent draft commits through the field, credited to its run", async () => {
    const edit = editing({ conflicts: {}, comparison: undefined });
    render(
      <RecordFieldList tableId="t1" columns={[column]} record={record} canEdit editing={edit} />,
    );

    await userEvent.click(screen.getByRole("button", { name: "accept draft c1" }));
    expect(edit.commitField).toHaveBeenCalledWith(record, "c1", "drafted", "run-9");
  });
});

describe("useRecordEditing", () => {
  it("discarding a conflict clears it and lands on the record as the server holds it", async () => {
    const fresh = { ...record, values: { c1: "Theirs" }, revision: 2 };
    mutation.fetchRecord.mockResolvedValue(fresh);
    mutation.readForComparison.mockResolvedValue(fresh);
    const onRecordUpdated = vi.fn();
    const { result } = renderHook(() =>
      useRecordEditing({
        tableId: "t1",
        record,
        open: true,
        onRecordUpdated,
        onGone: vi.fn(),
      }),
    );
    act(() =>
      useTableViewStore.getState().setConflict({
        recordId: "r1",
        pendingValues: { c1: "Mine" },
        fieldId: "c1",
      }),
    );
    await waitFor(() => expect(result.current.comparison).toEqual(fresh));

    await act(async () => {
      await result.current.discardConflict(record, "c1");
    });

    expect(useTableViewStore.getState().conflicts).toEqual({});
    expect(mutation.fetchRecord).toHaveBeenCalledWith("r1");
    expect(onRecordUpdated).toHaveBeenCalledWith(fresh);
  });

  function conflicted(onGone = vi.fn()) {
    const onRecordUpdated = vi.fn();
    const { result } = renderHook(() =>
      useRecordEditing({ tableId: "t1", record, open: true, onRecordUpdated, onGone }),
    );
    act(() =>
      useTableViewStore.getState().setConflict({
        recordId: "r1",
        pendingValues: { c1: "Mine" },
        fieldId: "c1",
        draftedByRunId: "run-7",
      }),
    );
    return { result, onRecordUpdated, onGone };
  }

  it("reloading a conflict re-applies the pending value against the fresh record", async () => {
    const fresh = { ...record, values: { c1: "Theirs" }, revision: 2 };
    const updated = { ...fresh, values: { c1: "Mine" }, revision: 3 };
    mutation.fetchRecord.mockResolvedValue(fresh);
    mutation.readForComparison.mockResolvedValue(fresh);
    mutation.commit.mockResolvedValue(updated);
    const { result, onRecordUpdated } = conflicted();
    await waitFor(() => expect(result.current.comparison).toEqual(fresh));

    await act(async () => {
      await result.current.reloadAndReapply(record, "c1", "Mine", "run-7");
    });

    expect(mutation.fetchRecord).toHaveBeenCalledWith("r1");
    expect(mutation.commit).toHaveBeenCalledWith(
      fresh,
      { c1: "Mine" },
      { inline: true, draftedByRunId: "run-7" },
    );
    await waitFor(() => expect(useTableViewStore.getState().conflicts).toEqual({}));
    expect(onRecordUpdated).toHaveBeenNthCalledWith(1, fresh);
    expect(onRecordUpdated).toHaveBeenNthCalledWith(2, updated);
  });

  it("a reload that finds the record gone toasts, clears the conflict and closes", async () => {
    mutation.fetchRecord.mockRejectedValue(new Error("Record not found"));
    mutation.readForComparison.mockResolvedValue(record);
    mutation.isRecordGone.mockReturnValue(true);
    const { result, onRecordUpdated, onGone } = conflicted();
    await waitFor(() => expect(result.current.comparison).toEqual(record));

    await act(async () => {
      await result.current.reloadAndReapply(record, "c1", "Mine", "run-7");
    });

    expect(toast.error).toHaveBeenCalledWith("Record not found");
    expect(useTableViewStore.getState().conflicts).toEqual({});
    expect(onGone).toHaveBeenCalledTimes(1);
    expect(mutation.commit).not.toHaveBeenCalled();
    expect(onRecordUpdated).not.toHaveBeenCalled();
  });

  it("a reload that fails otherwise toasts and keeps the pending edit", async () => {
    mutation.fetchRecord.mockRejectedValue(new Error("Network down"));
    mutation.readForComparison.mockResolvedValue(record);
    const { result, onGone } = conflicted();
    await waitFor(() => expect(result.current.comparison).toEqual(record));

    await act(async () => {
      await result.current.reloadAndReapply(record, "c1", "Mine", "run-7");
    });

    expect(toast.error).toHaveBeenCalledWith("Network down");
    expect(useTableViewStore.getState().conflicts).toEqual({
      r1: {
        c1: {
          recordId: "r1",
          pendingValues: { c1: "Mine" },
          fieldId: "c1",
          draftedByRunId: "run-7",
        },
      },
    });
    expect(onGone).not.toHaveBeenCalled();
    expect(mutation.commit).not.toHaveBeenCalled();
  });

  it("a field the server refused by name is shown under it, not as a conflict", async () => {
    mutation.commit.mockRejectedValue(new Error("invalid"));
    mutation.cellProblem.mockReturnValue("Too long");
    const { result } = renderHook(() =>
      useRecordEditing({
        tableId: "t1",
        record,
        open: true,
        onRecordUpdated: vi.fn(),
        onGone: vi.fn(),
      }),
    );

    act(() => result.current.commitField(record, "c1", "Mine"));

    await waitFor(() => expect(result.current.refused).toEqual({ "r1:c1": "Too long" }));
    expect(useTableViewStore.getState().conflicts).toEqual({});
  });

  it("a later accepted value clears the refusal shown under the field", async () => {
    mutation.commit.mockRejectedValueOnce(new Error("invalid"));
    mutation.cellProblem.mockReturnValue("Too long");
    const onRecordUpdated = vi.fn();
    const { result } = renderHook(() =>
      useRecordEditing({
        tableId: "t1",
        record,
        open: true,
        onRecordUpdated,
        onGone: vi.fn(),
      }),
    );
    act(() => result.current.commitField(record, "c1", "Mine"));
    await waitFor(() => expect(result.current.refused).toEqual({ "r1:c1": "Too long" }));

    const updated = { ...record, values: { c1: "Short" }, revision: 2 };
    mutation.commit.mockResolvedValue(updated);
    act(() => result.current.commitField(record, "c1", "Short"));

    await waitFor(() => expect(result.current.refused).toEqual({}));
    expect(onRecordUpdated).toHaveBeenCalledWith(updated);
  });
});
