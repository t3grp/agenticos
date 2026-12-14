import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { uploadRecordFile } from "@/lib/tables-api";
import type { ColumnDef, RecordFileRead } from "@/types/tables";
import { FileCell } from "./file-cell";

vi.mock("@/lib/tables-api", () => ({ uploadRecordFile: vi.fn() }));

const upload = vi.mocked(uploadRecordFile);

const column: ColumnDef = {
  id: "c1",
  label: "Attachments",
  type: "file",
  nullable: true,
  default: null,
  options: [],
  archived: false,
};

function file(id: string, filename: string): RecordFileRead {
  return {
    id,
    column_id: "c1",
    filename,
    mime_type: "application/pdf",
    size: 10,
    sha256: "abc",
    url: `/files/${id}/${filename}`,
    uploaded_at: "2026-12-14T00:00:00Z",
  };
}

function renderCell(overrides: Partial<Parameters<typeof FileCell>[0]> = {}) {
  const onChange = vi.fn();
  const props = {
    id: "cell-c1",
    tableId: "t1",
    recordId: "r1",
    column,
    value: [] as string[],
    files: [] as RecordFileRead[],
    onChange,
    ...overrides,
  };
  const view = render(<FileCell {...props} />);
  return { onChange, ...view };
}

function choose(container: HTMLElement, files: File[]) {
  const input = container.querySelector('input[type="file"]')!;
  fireEvent.change(input, { target: { files } });
  return input as HTMLInputElement;
}

beforeEach(() => vi.clearAllMocks());

describe("FileCell", () => {
  it("links each named file and removes a reference, nulling an emptied cell", async () => {
    const { onChange } = renderCell({
      value: ["f1", "f2"],
      files: [file("f1", "a.pdf"), file("f2", "b.pdf")],
    });

    expect(screen.getByRole("link", { name: "a.pdf" })).toHaveAttribute("href", "/files/f1/a.pdf");
    await userEvent.click(screen.getByRole("button", { name: "Remove a.pdf" }));
    expect(onChange).toHaveBeenCalledWith(["f2"]);
  });

  it("removing the last file nulls the cell rather than leaving an empty list", async () => {
    const { onChange } = renderCell({ value: ["f1"], files: [file("f1", "a.pdf")] });

    await userEvent.click(screen.getByRole("button", { name: "Remove a.pdf" }));
    expect(onChange).toHaveBeenCalledWith(null);
  });

  it("says a file it cannot name is unavailable, and offers no controls when disabled", () => {
    renderCell({ value: ["gone"], disabled: true });

    expect(screen.getByText("File unavailable")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("uploads chosen files in order and names them beside the ones already there", async () => {
    upload.mockResolvedValueOnce(file("f2", "b.pdf")).mockResolvedValueOnce(file("f3", "c.pdf"));
    const { container, onChange } = renderCell({
      value: ["f1"],
      files: [file("f1", "a.pdf")],
      column: { ...column, file_allowed_extensions: ["pdf", "png"] },
    });

    const input = choose(container, [new File(["b"], "b.pdf"), new File(["c"], "c.pdf")]);

    await waitFor(() => expect(onChange).toHaveBeenCalledWith(["f1", "f2", "f3"]));
    expect(upload).toHaveBeenCalledWith(
      "t1",
      "r1",
      "c1",
      expect.objectContaining({ name: "b.pdf" }),
    );
    expect(input.accept).toBe(".pdf,.png");
    expect(input.multiple).toBe(true);
    expect(input.value).toBe("");
  });

  it("a single-file column keeps only the last upload, and caps a longer list", async () => {
    upload.mockResolvedValue(file("f9", "new.pdf"));
    const single = renderCell({ column: { ...column, file_limit: 1 } });
    expect(single.container.querySelector('input[type="file"]')).not.toHaveProperty(
      "multiple",
      true,
    );
    choose(single.container, [new File(["x"], "x.pdf")]);
    await waitFor(() => expect(single.onChange).toHaveBeenCalledWith(["f9"]));
    single.unmount();

    upload.mockResolvedValueOnce(file("f2", "b.pdf")).mockResolvedValueOnce(file("f3", "c.pdf"));
    const capped = renderCell({ value: ["f1"], column: { ...column, file_limit: 2 } });
    choose(capped.container, [new File(["b"], "b.pdf"), new File(["c"], "c.pdf")]);
    await waitFor(() => expect(capped.onChange).toHaveBeenCalledWith(["f1", "f2"]));
  });

  it("says attaching while an upload flies and reports a refusal", async () => {
    let refuse!: (error: Error) => void;
    upload.mockReturnValue(
      new Promise((_resolve, reject) => {
        refuse = reject;
      }),
    );
    const { container, onChange } = renderCell();

    choose(container, [new File(["x"], "x.pdf")]);
    expect(await screen.findByRole("button", { name: "Attaching…" })).toBeDisabled();

    refuse(new Error("too big"));
    expect(await screen.findByText(/could not be attached/)).toBeTruthy();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("asks for the record to be saved first when there is nowhere to attach to", () => {
    renderCell({ tableId: undefined, recordId: undefined });

    expect(screen.getByText("Save the record first, then attach files.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Attach a file" })).toBeNull();
  });

  it("the attach button opens the file chooser; an empty choice uploads nothing", async () => {
    const { container } = renderCell();
    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    const click = vi.spyOn(input, "click");

    await userEvent.click(screen.getByRole("button", { name: "Attach a file" }));
    expect(click).toHaveBeenCalled();

    fireEvent.change(input, { target: { files: [] } });
    expect(upload).not.toHaveBeenCalled();
  });
});
