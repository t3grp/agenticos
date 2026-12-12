import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RecordBodySection } from "./record-body-section";
import {
  getRecordBody,
  getRecordBodyHistoryEntry,
  listRecordBodyHistory,
  restoreRecordBody,
  updateRecordBody,
  uploadRecordBodyAttachment,
} from "@/lib/tables-api";
import { ApiError } from "@/lib/api-error";

vi.mock("@/lib/tables-api", () => ({
  getRecordBody: vi.fn(),
  updateRecordBody: vi.fn(),
  uploadRecordBodyImage: vi.fn(),
  discardRecordBodyImage: vi.fn().mockResolvedValue(undefined),
  uploadRecordBodyAttachment: vi.fn(),
  discardRecordBodyAttachment: vi.fn().mockResolvedValue(undefined),
  listRecordBodyHistory: vi.fn(),
  getRecordBodyHistoryEntry: vi.fn(),
  restoreRecordBody: vi.fn(),
}));

beforeEach(() => {
  vi.useFakeTimers();
  vi.mocked(getRecordBody).mockResolvedValue({
    record_id: "record",
    body_markdown: "old",
    body_revision: 2,
    access: "write",
  });
  vi.mocked(updateRecordBody).mockImplementation(async (_table, _record, data) => ({
    record_id: "record",
    body_markdown: data.body_markdown,
    body_revision: data.expected_revision + 1,
    access: "write",
  }));
});
afterEach(() => vi.useRealTimers());

it("autosaves debounced against the body revision and reports saved", async () => {
  render(<RecordBodySection tableId="table" recordId="record" canEdit />);
  await act(async () => {});
  const input = screen.getByRole("textbox", { name: "Page" });
  fireEvent.change(input, { target: { value: "new" } });
  expect(screen.getByRole("status")).toHaveTextContent("Unsaved changes");
  expect(updateRecordBody).not.toHaveBeenCalled();
  await act(async () => vi.advanceTimersByTime(800));
  expect(updateRecordBody).toHaveBeenCalledWith("table", "record", {
    body_markdown: "new",
    expected_revision: 2,
  });
  expect(screen.getByRole("status")).toHaveTextContent("Saved");
});

it("pauses autosave on conflict and keeps the local text", async () => {
  vi.mocked(updateRecordBody).mockRejectedValue(
    new ApiError(409, "stale", {
      error: { code: "REVISION_CONFLICT", message: "stale", details: null },
    }),
  );
  render(<RecordBodySection tableId="table" recordId="record" canEdit />);
  await act(async () => {});
  const input = screen.getByRole("textbox", { name: "Page" });
  fireEvent.change(input, { target: { value: "mine" } });
  await act(async () => vi.advanceTimersByTime(800));
  expect(screen.getByText(/Someone else changed this page/)).toBeVisible();
  expect(input).toHaveValue("mine");
  fireEvent.change(input, { target: { value: "mine, edited" } });
  await act(async () => vi.advanceTimersByTime(1600));
  expect(updateRecordBody).toHaveBeenCalledOnce();
});

it("uploads a dropped file under the record and commits the insert at once", async () => {
  vi.mocked(uploadRecordBodyAttachment).mockResolvedValue({
    id: "att-1",
    url: "/api/tables/table/records/record/body/attachments/att-1/report.pdf?organization_id=org",
    filename: "report.pdf",
    mime_type: "application/pdf",
    size: 3,
    kind: "file",
  });
  render(<RecordBodySection tableId="table" recordId="record" canEdit />);
  await act(async () => {});
  expect(screen.getByRole("button", { name: "Attach file" })).toBeVisible();
  const input = screen.getByRole("textbox", { name: "Page" });
  if (input instanceof HTMLTextAreaElement) input.setSelectionRange(3, 3);
  const file = new File(["pdf"], "report.pdf", { type: "application/pdf" });
  fireEvent.drop(input, { dataTransfer: { files: [file] } });
  await act(async () => {});
  await act(async () => {});
  await act(async () => {});
  expect(uploadRecordBodyAttachment).toHaveBeenCalledWith("table", "record", file);
  expect(updateRecordBody).toHaveBeenCalledWith("table", "record", {
    body_markdown:
      'old[report.pdf](/api/tables/table/records/record/body/attachments/att-1/report.pdf?organization_id=org "file")',
    expected_revision: 2,
  });
});

it("lists history, previews a version and restores it", async () => {
  vi.mocked(listRecordBodyHistory).mockResolvedValue({
    record_id: "record",
    entries: [{ body_revision: 1, actor_user_id: null, created_at: "2026-12-12T00:00:00Z" }],
  });
  vi.mocked(getRecordBodyHistoryEntry).mockResolvedValue({
    record_id: "record",
    body_markdown: "older",
    body_revision: 1,
    access: "write",
  });
  vi.mocked(restoreRecordBody).mockResolvedValue({
    record_id: "record",
    body_markdown: "older",
    body_revision: 3,
    access: "write",
  });
  render(<RecordBodySection tableId="table" recordId="record" canEdit />);
  await act(async () => {});
  fireEvent.click(screen.getByRole("button", { name: "History" }));
  await act(async () => {});
  fireEvent.click(screen.getByRole("button", { name: "Version 1" }));
  await act(async () => {});
  expect(screen.getByText("older")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Restore this version" }));
  await act(async () => {});
  expect(restoreRecordBody).toHaveBeenCalledWith("table", "record", 1, 2);
  expect(screen.getByRole("textbox", { name: "Page" })).toHaveValue("older");
});
