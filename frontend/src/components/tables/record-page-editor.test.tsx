import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { RecordPageEditor } from "./record-page-editor";

vi.mock("@/components/chat/markdown-content", () => ({
  MarkdownContent: ({ content }: { content: string }) => <div>{content}</div>,
}));
vi.mock("@/hooks/use-table-image-upload", () => ({
  useTableImageUpload: () => vi.fn(async () => ({ id: "m1", url: "/api/tables/t1/media/m1" })),
}));
vi.mock("@/lib/tables-api", () => ({ discardTableImage: vi.fn() }));

function setup(value: string) {
  const onChange = vi.fn();
  const onCommit = vi.fn();
  const onCommitValue = vi.fn();
  render(
    <RecordPageEditor
      tableId="t1"
      id="page"
      label="Page"
      value={value}
      onChange={onChange}
      onCommit={onCommit}
      onCommitValue={onCommitValue}
    />,
  );
  return { onChange, onCommit, onCommitValue };
}

describe("RecordPageEditor", () => {
  it("an empty page is one placeholder line, no toolbar", async () => {
    setup("");
    expect(screen.getByText("Type / for commands")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Preview" })).toBeNull();
    await userEvent.click(screen.getByText("Type / for commands"));
    const area = screen.getByPlaceholderText("Type / for commands");
    fireEvent.change(area, { target: { value: "/" } });
    expect(await screen.findByRole("listbox")).toBeTruthy();
    await userEvent.click(screen.getByRole("option", { name: /Heading/ }));
    expect((screen.getByLabelText("Page") as HTMLTextAreaElement).value).toBe("## ");
  });

  it("blocks render until focused; Enter starts a new block", async () => {
    const { onChange } = setup("Hello\n\nWorld");
    expect(screen.getByText("Hello")).toBeTruthy();
    await userEvent.click(screen.getByText("Hello"));
    const area = screen.getByLabelText("Page") as HTMLTextAreaElement;
    area.setSelectionRange(5, 5);
    fireEvent.keyDown(area, { key: "Enter" });
    expect(onChange).toHaveBeenCalledWith("Hello\n\nWorld");
    expect(screen.getByPlaceholderText("Type / for commands")).toBeTruthy();
  });

  it("the + gutter inserts a block below with the slash menu open", async () => {
    setup("Hello");
    await userEvent.click(screen.getAllByRole("button", { name: "Add a block below" })[0]!);
    expect(await screen.findByRole("listbox")).toBeTruthy();
    expect(screen.getByPlaceholderText("Type / for commands")).toBeTruthy();
  });
});
