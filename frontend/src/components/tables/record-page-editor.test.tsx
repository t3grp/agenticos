import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { RecordPageEditor } from "./record-page-editor";
import { discardTableImage } from "@/lib/tables-api";

const upload = vi.hoisted(() => vi.fn(async () => ({ id: "m1", url: "/api/tables/t1/media/m1" })));

vi.mock("@/components/chat/markdown-content", () => ({
  MarkdownContent: ({ content }: { content: string }) => (
    <div>
      {content}
      {[...content.matchAll(/\[([ xX])\]/g)].map((match, index) => (
        <input key={index} type="checkbox" defaultChecked={match[1] !== " "} readOnly />
      ))}
      {content.includes("https://") && <a href="https://example.com">a link</a>}
      {content.includes("clipword") && (
        <video>
          <track kind="captions" />
        </video>
      )}
      {content.includes("buttonword") && <button type="button">inside</button>}
    </div>
  ),
}));
vi.mock("@/hooks/use-table-image-upload", () => ({
  useTableImageUpload: () => upload,
}));
vi.mock("@/lib/tables-api", () => ({ discardTableImage: vi.fn(async () => {}) }));

function setup(value: string, disabled = false) {
  const onChange = vi.fn();
  const onCommit = vi.fn();
  const onCommitValue = vi.fn();
  const props = {
    tableId: "t1",
    id: "page",
    label: "Page",
    onChange,
    onCommit,
    onCommitValue,
  };
  const view = render(<RecordPageEditor {...props} value={value} disabled={disabled} />);
  return {
    ...view,
    onChange,
    onCommit,
    onCommitValue,
    rerenderValue: (next: string, nextDisabled = disabled) =>
      view.rerender(<RecordPageEditor {...props} value={next} disabled={nextDisabled} />),
  };
}

const area = () => screen.getByLabelText("Page") as HTMLTextAreaElement;

async function openBlock(text: string) {
  const block = [...document.querySelectorAll("div")]
    .filter((element) => element.textContent === text)
    .at(-1);
  if (!block) throw new Error(`no rendered block ${JSON.stringify(text)}`);
  await userEvent.click(block);
  return area();
}

function key(element: HTMLElement, init: Record<string, unknown>) {
  fireEvent.keyDown(element, init);
}

beforeEach(() => {
  vi.clearAllMocks();
  upload.mockResolvedValue({ id: "m1", url: "/api/tables/t1/media/m1" });
});

describe("RecordPageEditor", () => {
  it("an empty page is one placeholder line, no toolbar", async () => {
    setup("");
    expect(screen.getByText("Type / for commands")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Preview" })).toBeNull();
    await userEvent.click(screen.getByText("Type / for commands"));
    const editor = screen.getByPlaceholderText("Type / for commands");
    fireEvent.change(editor, { target: { value: "/" } });
    expect(await screen.findByRole("listbox")).toBeTruthy();
    await userEvent.click(screen.getByRole("option", { name: /Heading/ }));
    expect(area().value).toBe("## ");
  });

  it("blocks render until focused; Enter starts a new block", async () => {
    const { onChange } = setup("Hello\n\nWorld");
    expect(screen.getByText("Hello")).toBeTruthy();
    const editor = await openBlock("Hello");
    editor.setSelectionRange(5, 5);
    key(editor, { key: "Enter" });
    expect(onChange).toHaveBeenCalledWith("Hello\n\nWorld");
    expect(screen.getByPlaceholderText("Type / for commands")).toBeTruthy();
  });

  it("the + gutter inserts a block below with the slash menu open", async () => {
    setup("Hello");
    const add = screen.getAllByRole("button", { name: "Add a block below" })[0]!;
    fireEvent.mouseDown(add);
    await userEvent.click(add);
    expect(await screen.findByRole("listbox")).toBeTruthy();
    expect(screen.getByPlaceholderText("Type / for commands")).toBeTruthy();
  });

  it("typing emits the joined page, and an outside change is adopted", async () => {
    const { onChange, rerenderValue } = setup("Hello\n\nWorld");
    const editor = await openBlock("Hello");
    fireEvent.change(editor, { target: { value: "Hello!" } });
    expect(onChange).toHaveBeenCalledWith("Hello!\n\nWorld");

    // The value this editor just emitted does not clobber the block on screen.
    rerenderValue("Hello!\n\nWorld");
    expect(area().value).toBe("Hello!");

    // A discard or reload replaces the blocks and closes the editor.
    rerenderValue("Fresh\n\nPage");
    expect(screen.queryByLabelText("Page")).toBeNull();
    expect(screen.getByText("Fresh")).toBeTruthy();
    expect(screen.getByText("Page")).toBeTruthy();
  });

  it("every kind of block opens in its own dress", async () => {
    setup("## Head\n\n> quote\n\n```\ncode\n```\n\n- item\n\n| A |\n\n---\n\nplain");
    for (const text of ["## Head", "> quote", "- item", "| A |", "---", "plain"]) {
      const editor = await openBlock(text);
      expect(editor.value).toBe(text);
      fireEvent.blur(editor, { relatedTarget: document.body });
    }
    expect((await openBlock("```\ncode\n```")).value).toContain("code");
  });

  it("Enter and F2 open a rendered block; other keys and disabled do not", async () => {
    const { rerenderValue } = setup("Hello");
    const block = screen.getByText("Hello").closest("[role='button']")!;
    key(block as HTMLElement, { key: "x" });
    expect(screen.queryByLabelText("Page")).toBeNull();
    key(block as HTMLElement, { key: "F2" });
    expect(area().value).toBe("Hello");

    rerenderValue("Hello", true);
    expect(screen.queryByLabelText("Page")).toBeNull();
    expect(screen.queryByRole("button", { name: "Add a block below" })).toBeNull();
    await userEvent.click(screen.getByText("Hello"));
    expect(screen.queryByLabelText("Page")).toBeNull();
  });

  it("a disabled empty page shows nothing to type into", () => {
    setup("", true);
    expect(screen.queryByText("Type / for commands")).toBeNull();
  });

  it("clicking a link, video or button inside a block does not open it", async () => {
    setup("see https://example.com\n\nclipword\n\nbuttonword");
    await userEvent.click(screen.getByRole("link", { name: "a link" }));
    expect(screen.queryByLabelText("Page")).toBeNull();
    const video = document.querySelector("video")!;
    fireEvent.click(video);
    expect(screen.queryByLabelText("Page")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "inside" }));
    expect(screen.queryByLabelText("Page")).toBeNull();
  });

  it("ticking a to-do commits the page with that box flipped", async () => {
    const { onCommitValue } = setup("- [ ] one\n- [x] two");
    const boxes = screen.getAllByRole("checkbox");
    await userEvent.click(boxes[1]!);
    expect(onCommitValue).toHaveBeenCalledWith("- [ ] one\n- [ ] two");
    await userEvent.click(screen.getAllByRole("checkbox")[0]!);
    expect(onCommitValue).toHaveBeenLastCalledWith("- [x] one\n- [ ] two");
  });

  it("leaving the editor commits; moving inside it does not", async () => {
    const { onCommit, container } = setup("Hello\n\nWorld");
    const editor = await openBlock("Hello");
    fireEvent.focusOut(container.firstChild!, { relatedTarget: editor });
    expect(onCommit).not.toHaveBeenCalled();
    fireEvent.focusOut(container.firstChild!, { relatedTarget: document.body });
    expect(onCommit).toHaveBeenCalledTimes(1);
    expect(screen.queryByLabelText("Page")).toBeNull();
  });

  it("the slash menu filters, wraps with arrows, and says when nothing matches", async () => {
    setup("");
    await userEvent.click(screen.getByText("Type / for commands"));
    fireEvent.change(area(), { target: { value: "/head" } });
    expect(screen.getAllByRole("option")).toHaveLength(1);
    expect(screen.getByRole("option", { name: /Heading/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );

    fireEvent.change(area(), { target: { value: "/" } });
    const options = screen.getAllByRole("option");
    expect(options.length).toBeGreaterThan(5);
    key(area(), { key: "ArrowUp" });
    expect(options.at(-1)).toHaveAttribute("aria-selected", "true");
    key(area(), { key: "ArrowDown" });
    expect(options[0]).toHaveAttribute("aria-selected", "true");
    fireEvent.mouseEnter(options[2]!);
    expect(options[2]).toHaveAttribute("aria-selected", "true");
    fireEvent.mouseDown(options[2]!);
    key(area(), { key: "Enter" });
    expect(area().value).toBe("- [ ] ");

    fireEvent.change(area(), { target: { value: "/" } });
    key(area(), { key: "a" });
    expect(await screen.findByRole("listbox")).toBeTruthy();
    fireEvent.change(area(), { target: { value: "/zzz" } });
    expect(screen.getByText("No matching blocks")).toBeTruthy();
    key(area(), { key: "ArrowDown" });
    expect(screen.getByText("No matching blocks")).toBeTruthy();
  });

  it("Escape closes the slash menu, clearing a typed slash", async () => {
    setup("Hello");
    await userEvent.click(screen.getAllByRole("button", { name: "Add a block below" })[0]!);
    expect(await screen.findByRole("listbox")).toBeTruthy();
    key(area(), { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(area().value).toBe("");

    fireEvent.change(area(), { target: { value: "/quo" } });
    expect(await screen.findByRole("listbox")).toBeTruthy();
    key(area(), { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(area().value).toBe("");
  });

  it.each([
    ["Text", ""],
    ["To-do list", "- [ ] "],
    ["Bulleted list", "- "],
    ["Numbered list", "1. "],
    ["Quote", "> "],
    ["Code block", "```\n\n```"],
  ])("the slash menu inserts a %s block", async (label, text) => {
    setup("");
    await userEvent.click(screen.getByText("Type / for commands"));
    fireEvent.change(area(), { target: { value: "/" } });
    await userEvent.click(screen.getByRole("option", { name: label }));
    expect(area().value).toBe(text);
  });

  it("a divider lands with a fresh block under it", async () => {
    const { onChange } = setup("Hello");
    const editor = await openBlock("Hello");
    fireEvent.change(editor, { target: { value: "/" } });
    await userEvent.click(screen.getByRole("option", { name: "Divider" }));
    expect(onChange).toHaveBeenCalledWith("---");
    expect(screen.getByPlaceholderText("Type / for commands")).toBeTruthy();
  });

  it("choosing image or video opens the file picker for that kind", async () => {
    const { container } = setup("");
    const input = container.querySelector<HTMLInputElement>('input[type="file"]')!;
    const click = vi.spyOn(input, "click").mockImplementation(() => {});
    await userEvent.click(screen.getByText("Type / for commands"));
    fireEvent.change(area(), { target: { value: "/" } });
    await userEvent.click(screen.getByRole("option", { name: "Image" }));
    expect(input.accept).toBe("image/*");
    expect(click).toHaveBeenCalledTimes(1);

    fireEvent.change(area(), { target: { value: "/" } });
    await userEvent.click(screen.getByRole("option", { name: "Video" }));
    expect(input.accept).toBe("video/mp4,video/webm");
    expect(click).toHaveBeenCalledTimes(2);
  });

  it("a picked image replaces the slash block and commits", async () => {
    const { container, onCommitValue } = setup("Hello");
    const input = container.querySelector<HTMLInputElement>('input[type="file"]')!;
    vi.spyOn(input, "click").mockImplementation(() => {});
    await userEvent.click(screen.getAllByRole("button", { name: "Add a block below" })[0]!);
    await userEvent.click(await screen.findByRole("option", { name: "Image" }));
    const file = new File(["png"], "shot.png", { type: "image/png" });
    fireEvent.change(input, { target: { files: [file] } });
    await waitFor(() =>
      expect(onCommitValue).toHaveBeenCalledWith("Hello\n\n![](/api/tables/t1/media/m1)"),
    );
    expect(upload).toHaveBeenCalledWith(file);
    expect(screen.getByPlaceholderText("Type / for commands")).toBeTruthy();
  });

  it("pasting media after text appends it; other files are ignored", async () => {
    const { onCommitValue } = setup("Hello");
    const editor = await openBlock("Hello");
    fireEvent.paste(editor, { clipboardData: { files: [] } });
    const note = new File(["x"], "note.txt", { type: "text/plain" });
    fireEvent.paste(editor, { clipboardData: { files: [note] } });
    expect(upload).not.toHaveBeenCalled();

    const clip = new File(["mp4"], "clip.mp4", { type: "video/mp4" });
    fireEvent.paste(editor, { clipboardData: { files: [note, clip] } });
    await waitFor(() =>
      expect(onCommitValue).toHaveBeenCalledWith(
        "Hello\n\n[Video](/api/tables/t1/media/m1#t3-video)",
      ),
    );
  });

  it("dropping files on the page adds them; dragging shows where they land", async () => {
    const { container, onCommitValue } = setup("Hello");
    const root = container.firstChild as HTMLElement;
    fireEvent.dragOver(root, { dataTransfer: { types: ["text/plain"], files: [] } });
    expect(root.className).not.toContain("ring-2");
    fireEvent.dragOver(root, { dataTransfer: { types: ["Files"], files: [] } });
    expect(root.className).toContain("ring-2");
    fireEvent.dragLeave(root);
    expect(root.className).not.toContain("ring-2");

    fireEvent.drop(root, { dataTransfer: { types: [], files: [] } });
    expect(upload).not.toHaveBeenCalled();
    const file = new File(["png"], "shot.png", { type: "image/png" });
    fireEvent.drop(root, { dataTransfer: { types: ["Files"], files: [file] } });
    await waitFor(() =>
      expect(onCommitValue).toHaveBeenCalledWith("Hello\n\n![](/api/tables/t1/media/m1)"),
    );
  });

  it("the file picker with nothing picked, or picked unprompted, still lands safely", async () => {
    const { container, onCommitValue } = setup("Hello");
    const input = container.querySelector<HTMLInputElement>('input[type="file"]')!;
    fireEvent.change(input, { target: { files: null } });
    expect(upload).not.toHaveBeenCalled();
    const file = new File(["png"], "shot.png", { type: "image/png" });
    fireEvent.change(input, { target: { files: [file] } });
    await waitFor(() =>
      expect(onCommitValue).toHaveBeenCalledWith("Hello\n\n![](/api/tables/t1/media/m1)"),
    );
  });

  it("media picked for a block the page no longer has appends instead", async () => {
    const { container, onCommitValue, rerenderValue } = setup("Hello\n\nWorld");
    const input = container.querySelector<HTMLInputElement>('input[type="file"]')!;
    vi.spyOn(input, "click").mockImplementation(() => {});
    await userEvent.click(screen.getAllByRole("button", { name: "Add a block below" })[1]!);
    await userEvent.click(await screen.findByRole("option", { name: "Image" }));
    rerenderValue("Hello");
    const file = new File(["png"], "shot.png", { type: "image/png" });
    fireEvent.change(input, { target: { files: [file] } });
    await waitFor(() =>
      expect(onCommitValue).toHaveBeenCalledWith("Hello\n\n![](/api/tables/t1/media/m1)"),
    );
  });

  it("a disabled page takes no dropped files", () => {
    const { container } = setup("Hello", true);
    const file = new File(["png"], "shot.png", { type: "image/png" });
    fireEvent.drop(container.firstChild!, { dataTransfer: { types: ["Files"], files: [file] } });
    expect(upload).not.toHaveBeenCalled();
  });

  it("while an upload flies, another paste waits and the page says so", async () => {
    let land!: (value: { id: string; url: string }) => void;
    upload.mockReturnValueOnce(
      new Promise((resolve) => {
        land = resolve;
      }),
    );
    const { onCommitValue } = setup("");
    await userEvent.click(screen.getByText("Type / for commands"));
    const file = new File(["png"], "shot.png", { type: "image/png" });
    fireEvent.paste(area(), { clipboardData: { files: [file] } });
    expect(await screen.findByRole("status")).toHaveTextContent("Uploading…");
    fireEvent.paste(area(), { clipboardData: { files: [file] } });
    expect(upload).toHaveBeenCalledTimes(1);
    await act(async () => land({ id: "m1", url: "/api/tables/t1/media/m1" }));
    await waitFor(() => expect(onCommitValue).toHaveBeenCalledWith("![](/api/tables/t1/media/m1)"));
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("a failed or oversized upload is said, and finished uploads are discarded", async () => {
    upload.mockRejectedValueOnce(new Error("offline"));
    setup("Hello");
    const editor = await openBlock("Hello");
    const file = new File(["png"], "shot.png", { type: "image/png" });
    fireEvent.paste(editor, { clipboardData: { files: [file] } });
    expect(await screen.findByRole("alert")).toHaveTextContent(/Could not add that file/);

    const huge = new File(["png"], "huge.png", { type: "image/png" });
    Object.defineProperty(huge, "size", { value: 101 * 1024 * 1024 });
    fireEvent.paste(area(), { clipboardData: { files: [file, huge] } });
    await waitFor(() => expect(discardTableImage).toHaveBeenCalledWith("t1", "m1"));
    expect(screen.getByRole("alert")).toBeTruthy();
  });

  it("the selection toolbar wraps bold, italic, code and links", async () => {
    for (const [label, wrapped] of [
      ["Bold", "**Hello** world"],
      ["Italic", "_Hello_ world"],
      ["Code block", "`Hello` world"],
      ["Insert link", "[Hello](https://) world"],
    ] as const) {
      const { onChange, unmount } = setup("Hello world");
      const editor = await openBlock("Hello world");
      editor.setSelectionRange(0, 5);
      fireEvent.select(editor);
      const button = await screen.findByRole("button", { name: label });
      fireEvent.mouseDown(button);
      await userEvent.click(button);
      expect(onChange).toHaveBeenCalledWith(wrapped);
      unmount();
    }
  });

  it("no toolbar for a collapsed selection", async () => {
    setup("Hello world");
    const editor = await openBlock("Hello world");
    editor.setSelectionRange(5, 5);
    fireEvent.select(editor);
    expect(screen.queryByRole("button", { name: "Bold" })).toBeNull();
  });

  it("Ctrl/Cmd B, I and K wrap the selection in place", async () => {
    const { onChange } = setup("Hello world");
    let editor = await openBlock("Hello world");
    editor.setSelectionRange(0, 5);
    key(editor, { key: "b", ctrlKey: true });
    expect(onChange).toHaveBeenLastCalledWith("**Hello** world");

    editor = area();
    editor.setSelectionRange(0, 5);
    key(editor, { key: "I", metaKey: true });
    expect(onChange).toHaveBeenLastCalledWith("_**Hel_lo** world");

    editor = area();
    const before = onChange.mock.calls.length;
    editor.setSelectionRange(0, 5);
    key(editor, { key: "x", ctrlKey: true });
    expect(onChange.mock.calls.length).toBe(before);

    const link = setup("Hello world");
    const linkEditor = await openBlock("Hello world");
    linkEditor.setSelectionRange(0, 5);
    key(linkEditor, { key: "k", metaKey: true });
    expect(link.onChange).toHaveBeenCalledWith("[Hello](https://) world");
  });

  it("Enter continues lists, leaves an empty item, and splits plain text", async () => {
    const cases: [string, number, string][] = [
      ["- one", 5, "- one\n- "],
      ["- [ ] task", 10, "- [ ] task\n- [ ] "],
      ["2. second", 9, "2. second\n3. "],
      ["- one\n- ", 8, "- one"],
      ["- ", 2, ""],
      ["Helloworld", 5, "Hello\n\nworld"],
    ];
    for (const [value, caret, emitted] of cases) {
      const { onChange, unmount } = setup(value);
      const editor = await openBlock(value);
      editor.setSelectionRange(caret, caret);
      key(editor, { key: "Enter" });
      expect(onChange).toHaveBeenCalledWith(emitted);
      unmount();
    }
  });

  it("Enter inside code or a table, with Shift, or composing stays in the block", async () => {
    const { onChange } = setup("```\ncode\n```\n\n| A |\n| - |\n\nplain");
    let editor = await openBlock("```\ncode\n```");
    key(editor, { key: "Enter" });
    expect(onChange).not.toHaveBeenCalled();

    editor = await openBlock("| A |\n| - |");
    key(editor, { key: "Enter" });
    expect(onChange).not.toHaveBeenCalled();

    editor = await openBlock("plain");
    editor.setSelectionRange(5, 5);
    key(editor, { key: "Enter", shiftKey: true });
    key(editor, { key: "Enter", isComposing: true });
    expect(onChange).not.toHaveBeenCalled();
  });

  it("Backspace at a block's start merges it into the one above", async () => {
    const { onChange } = setup("Hello\n\nWorld");
    let editor = await openBlock("World");
    editor.setSelectionRange(0, 0);
    key(editor, { key: "Backspace" });
    expect(onChange).toHaveBeenCalledWith("HelloWorld");
    expect(area().value).toBe("HelloWorld");

    editor = area();
    editor.setSelectionRange(3, 3);
    key(editor, { key: "Backspace" });
    expect(onChange).toHaveBeenCalledTimes(1);
    editor.setSelectionRange(0, 0);
    key(editor, { key: "Backspace" });
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it("arrow keys walk between blocks, not within a multiline one", async () => {
    setup("Hello\n\nline one\nline two\n\nWorld");
    let editor = await openBlock("World");
    editor.setSelectionRange(0, 0);
    key(editor, { key: "ArrowUp" });
    expect(area().value).toBe("line one\nline two");

    editor = area();
    editor.setSelectionRange(editor.value.length, editor.value.length);
    key(editor, { key: "ArrowUp" });
    expect(area().value).toBe("line one\nline two");
    editor.setSelectionRange(0, 0);
    key(editor, { key: "ArrowDown" });
    expect(area().value).toBe("line one\nline two");

    editor.setSelectionRange(editor.value.length, editor.value.length);
    key(editor, { key: "ArrowDown" });
    expect(area().value).toBe("World");
    key(area(), { key: "ArrowDown" });
    expect(area().value).toBe("World");

    editor = await openBlock("Hello");
    editor.setSelectionRange(0, 0);
    key(editor, { key: "ArrowUp" });
    expect(area().value).toBe("Hello");
  });

  it("dragging a block by its handle reorders the page and commits", async () => {
    const { onCommitValue } = setup("Alpha\n\nBeta\n\nGamma");
    const handles = screen.getAllByRole("button", { name: "Drag to move block" });
    const blockOf = (handle: HTMLElement) => handle.parentElement!.parentElement!;
    const dataTransfer = { setData: vi.fn(), effectAllowed: "", types: [], files: [] };

    fireEvent.dragOver(blockOf(handles[1]!), { dataTransfer });
    fireEvent.dragStart(handles[0]!, { dataTransfer });
    expect(dataTransfer.setData).toHaveBeenCalledWith("text/plain", "0");
    fireEvent.dragOver(blockOf(handles[2]!), { dataTransfer });
    expect(blockOf(handles[2]!).className).toContain("border-t-2");
    fireEvent.drop(blockOf(handles[2]!), { dataTransfer });
    expect(onCommitValue).toHaveBeenCalledWith("Beta\n\nAlpha\n\nGamma");

    const handlesNow = screen.getAllByRole("button", { name: "Drag to move block" });
    fireEvent.dragStart(handlesNow[2]!, { dataTransfer });
    fireEvent.dragOver(blockOf(handlesNow[0]!), { dataTransfer });
    fireEvent.drop(blockOf(handlesNow[0]!), { dataTransfer });
    expect(onCommitValue).toHaveBeenLastCalledWith("Gamma\n\nBeta\n\nAlpha");

    const last = screen.getAllByRole("button", { name: "Drag to move block" });
    fireEvent.dragStart(last[0]!, { dataTransfer });
    fireEvent.dragEnd(last[0]!);
    fireEvent.drop(blockOf(last[1]!), { dataTransfer: { types: [], files: [] } });
    expect(onCommitValue).toHaveBeenCalledTimes(2);
  });
});
