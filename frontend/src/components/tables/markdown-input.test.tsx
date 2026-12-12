import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { MarkdownInput } from "./markdown-input";
import { uploadTableImage, discardTableImage, type RecordBodyAttachment } from "@/lib/tables-api";
vi.mock("@/lib/tables-api", () => ({ uploadTableImage: vi.fn(), discardTableImage: vi.fn() }));
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(discardTableImage).mockResolvedValue(undefined);
});
const image = () => new File(["png"], "image.png", { type: "image/png" });
function Editor() {
  const [value, setValue] = useState("");
  return (
    <MarkdownInput
      id="body"
      aria-label="Body"
      value={value}
      onValueChange={setValue}
      onImageInserted={vi.fn()}
      tableId="table"
    />
  );
}
it("inserts a block by pointer and closes its menu when scrolling", async () => {
  render(<Editor />);
  const input = screen.getByRole("textbox", { name: "Body" });
  await userEvent.type(input, "/");
  await userEvent.click(screen.getByRole("button", { name: "To-do list" }));
  expect(input).toHaveValue("- [ ] ");
  await userEvent.clear(input);
  await userEvent.type(input, "/");
  fireEvent.scroll(input);
  expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
});
it("returns the caret after a successfully pasted image", async () => {
  vi.mocked(uploadTableImage).mockResolvedValueOnce({ id: "one", url: "/image" });
  render(<Editor />);
  const input = screen.getByRole("textbox", { name: "Body" });
  await userEvent.click(input);
  fireEvent.paste(input, { clipboardData: { files: [image()] } });
  await waitFor(() => expect(input).toHaveValue("![](/image)"));
  if (!(input instanceof HTMLTextAreaElement)) throw new Error("Expected a textarea");
  await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
  expect(input.selectionStart).toBe(11);
});
it("leaves plain clipboard text and read-only fields to the native input", () => {
  const props = {
    id: "body",
    "aria-label": "Body",
    value: "Keep",
    onValueChange: vi.fn(),
    onImageInserted: vi.fn(),
  };
  const { rerender } = render(<MarkdownInput {...props} tableId="table" />);
  expect(fireEvent.paste(screen.getByRole("textbox"), { clipboardData: { files: [] } })).toBe(true);
  rerender(<MarkdownInput {...props} tableId="table" readOnly />);
  expect(
    fireEvent.paste(screen.getByRole("textbox"), { clipboardData: { files: [image()] } }),
  ).toBe(true);
  expect(uploadTableImage).not.toHaveBeenCalled();
});
it("rejects missing table context and images larger than 5 MiB before upload", async () => {
  const props = {
    id: "body",
    "aria-label": "Body",
    value: "Keep",
    onValueChange: vi.fn(),
    onImageInserted: vi.fn(),
  };
  const { rerender } = render(<MarkdownInput {...props} />);
  fireEvent.paste(screen.getByRole("textbox"), { clipboardData: { files: [image()] } });
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not add that file");
  rerender(<MarkdownInput {...props} tableId="table" />);
  fireEvent.paste(screen.getByRole("textbox"), {
    clipboardData: {
      files: [new File([new Uint8Array(5 * 1024 * 1024 + 1)], "large.png", { type: "image/png" })],
    },
  });
  expect(uploadTableImage).not.toHaveBeenCalled();
});
it("discards a completed upload after a concurrent document change", async () => {
  let finish: ((value: { id: string; url: string }) => void) | undefined;
  vi.mocked(uploadTableImage).mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  const props = {
    id: "body",
    "aria-label": "Body",
    onValueChange: vi.fn(),
    onImageInserted: vi.fn(),
    tableId: "table",
  };
  const { rerender } = render(<MarkdownInput {...props} value="Original" />);
  fireEvent.paste(screen.getByRole("textbox"), { clipboardData: { files: [image()] } });
  rerender(<MarkdownInput {...props} value="Changed elsewhere" />);
  finish?.({ id: "stale", url: "/stale" });
  await waitFor(() => expect(discardTableImage).toHaveBeenCalledWith("table", "stale"));
  expect(props.onValueChange).not.toHaveBeenCalled();
});
it("surfaces failed cleanup rather than claiming the paste succeeded", async () => {
  vi.mocked(uploadTableImage)
    .mockResolvedValueOnce({ id: "first", url: "/first" })
    .mockRejectedValueOnce(new Error("Quota"));
  vi.mocked(discardTableImage).mockRejectedValueOnce(new Error("Disconnected"));
  render(<Editor />);
  fireEvent.paste(screen.getByRole("textbox"), { clipboardData: { files: [image(), image()] } });
  await waitFor(() => expect(discardTableImage).toHaveBeenCalledWith("table", "first"));
  expect(screen.getByRole("alert")).toHaveTextContent("Could not add that file");
  expect(screen.getByRole("textbox")).toHaveValue("");
});
it("inserts a dropped image through a record-scoped upload", async () => {
  const uploadImage = vi.fn().mockResolvedValue({ id: "one", url: "/body-image" });
  function DropEditor() {
    const [value, setValue] = useState("");
    return (
      <MarkdownInput
        id="page"
        aria-label="Page"
        value={value}
        onValueChange={setValue}
        onImageInserted={vi.fn()}
        uploadImage={uploadImage}
        discardImage={vi.fn().mockResolvedValue(undefined)}
      />
    );
  }
  render(<DropEditor />);
  const input = screen.getByRole("textbox", { name: "Page" });
  fireEvent.drop(input, { dataTransfer: { files: [image()] } });
  await waitFor(() => expect(input).toHaveValue("![](/body-image)"));
  expect(uploadImage).toHaveBeenCalledOnce();
  expect(uploadTableImage).not.toHaveBeenCalled();
});

const attachment = (over: Partial<RecordBodyAttachment> = {}): RecordBodyAttachment => ({
  id: "att-1",
  url: "/api/tables/table/records/record/body/attachments/att-1/report.pdf?organization_id=org",
  filename: "report.pdf",
  mime_type: "application/pdf",
  size: 3,
  kind: "file",
  ...over,
});
function AttachmentEditor({
  uploadAttachment,
  discardAttachment = vi.fn().mockResolvedValue(undefined),
  onImageInserted = vi.fn(),
}: {
  uploadAttachment: (file: File) => Promise<RecordBodyAttachment>;
  discardAttachment?: (id: string) => Promise<void>;
  onImageInserted?: (value: string) => void;
}) {
  const [value, setValue] = useState("");
  return (
    <MarkdownInput
      id="page"
      aria-label="Page"
      value={value}
      onValueChange={setValue}
      onImageInserted={onImageInserted}
      uploadImage={vi.fn().mockResolvedValue({ id: "img", url: "/body-image" })}
      discardImage={vi.fn().mockResolvedValue(undefined)}
      uploadAttachment={uploadAttachment}
      discardAttachment={discardAttachment}
    />
  );
}
const pickerOf = (container: HTMLElement) =>
  container.querySelector<HTMLInputElement>('input[type="file"]')!;

it("inserts a picked file from the slash menu as a titled link, escaping its name", async () => {
  const uploadAttachment = vi.fn().mockResolvedValue(attachment({ filename: "a [b]\\c.pdf" }));
  const { container } = render(<AttachmentEditor uploadAttachment={uploadAttachment} />);
  const input = screen.getByRole("textbox", { name: "Page" });
  await userEvent.type(input, "/file");
  await userEvent.click(screen.getByRole("button", { name: "File" }));
  const picker = pickerOf(container);
  expect(picker.accept).toContain(".pdf");
  fireEvent.change(picker, {
    target: { files: [new File(["pdf"], "a [b]\\c.pdf", { type: "application/pdf" })] },
  });
  await waitFor(() =>
    expect(input).toHaveValue(
      '[a \\[b\\]\\\\c.pdf](/api/tables/table/records/record/body/attachments/att-1/report.pdf?organization_id=org "file")',
    ),
  );
});

it("opens a video-only picker from the slash video block", async () => {
  const uploadAttachment = vi.fn().mockResolvedValue(
    attachment({
      filename: "clip.mp4",
      mime_type: "video/mp4",
      kind: "video",
      url: "/api/tables/table/records/record/body/attachments/att-1/clip.mp4?organization_id=org",
    }),
  );
  const { container } = render(<AttachmentEditor uploadAttachment={uploadAttachment} />);
  const input = screen.getByRole("textbox", { name: "Page" });
  await userEvent.type(input, "/video");
  await userEvent.click(screen.getByRole("button", { name: "Video" }));
  const picker = pickerOf(container);
  expect(picker.accept).toContain(".mp4");
  expect(picker.accept).not.toContain(".pdf");
  fireEvent.change(picker, {
    target: { files: [new File(["mp4"], "clip.mp4", { type: "video/mp4" })] },
  });
  await waitFor(() => expect(input).toHaveValue(expect.stringContaining('clip.mp4](')));
  expect(input).toHaveValue(expect.stringContaining('"video")'));
});

it("inserts dropped pdf and video files and pasted audio by kind", async () => {
  const uploadAttachment = vi
    .fn()
    .mockResolvedValueOnce(attachment())
    .mockResolvedValueOnce(
      attachment({ id: "att-2", filename: "clip.webm", kind: "video", url: "/clip.webm" }),
    )
    .mockResolvedValueOnce(
      attachment({ id: "att-3", filename: "note.mp3", kind: "audio", url: "/note.mp3" }),
    );
  render(<AttachmentEditor uploadAttachment={uploadAttachment} />);
  const input = screen.getByRole("textbox", { name: "Page" });
  fireEvent.drop(input, {
    dataTransfer: {
      files: [
        new File(["pdf"], "report.pdf", { type: "application/pdf" }),
        new File(["webm"], "clip.webm", { type: "video/webm" }),
      ],
    },
  });
  await waitFor(() =>
    expect(input).toHaveValue(expect.stringContaining('[clip.webm](/clip.webm "video")')),
  );
  expect(input).toHaveValue(expect.stringContaining('"file")'));
  fireEvent.paste(input, {
    clipboardData: { files: [new File(["mp3"], "note.mp3", { type: "audio/mpeg" })] },
  });
  await waitFor(() =>
    expect(input).toHaveValue(expect.stringContaining('[note.mp3](/note.mp3 "audio")')),
  );
});

it("leaves non-images untouched and hides the file block without attachments", async () => {
  render(<Editor />);
  const input = screen.getByRole("textbox", { name: "Body" });
  fireEvent.drop(input, {
    dataTransfer: { files: [new File(["pdf"], "report.pdf", { type: "application/pdf" })] },
  });
  fireEvent.paste(input, {
    clipboardData: { files: [new File(["pdf"], "report.pdf", { type: "application/pdf" })] },
  });
  expect(input).toHaveValue("");
  expect(uploadTableImage).not.toHaveBeenCalled();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  await userEvent.type(input, "/");
  expect(screen.queryByRole("button", { name: "File" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Video" }));
  expect(input).toHaveValue("[Video](https://example.com/video.mp4)");
});

it("rejects attachments over 50 MiB and images over 5 MiB before upload", async () => {
  const uploadAttachment = vi.fn();
  render(<AttachmentEditor uploadAttachment={uploadAttachment} />);
  const input = screen.getByRole("textbox", { name: "Page" });
  const big = new File(["x"], "big.mp4", { type: "video/mp4" });
  Object.defineProperty(big, "size", { value: 50 * 1024 * 1024 + 1 });
  fireEvent.drop(input, { dataTransfer: { files: [big] } });
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not add that file");
  expect(uploadAttachment).not.toHaveBeenCalled();
  const bigImage = new File(["x"], "big.png", { type: "image/png" });
  Object.defineProperty(bigImage, "size", { value: 5 * 1024 * 1024 + 1 });
  fireEvent.drop(input, { dataTransfer: { files: [bigImage] } });
  expect(uploadAttachment).not.toHaveBeenCalled();
  expect(input).toHaveValue("");
});

it("discards a completed attachment upload after a concurrent document change", async () => {
  let finish: ((value: RecordBodyAttachment) => void) | undefined;
  const uploadAttachment = vi.fn(
    () =>
      new Promise<RecordBodyAttachment>((resolve) => {
        finish = resolve;
      }),
  );
  const discardAttachment = vi.fn().mockResolvedValue(undefined);
  const props = {
    id: "page",
    "aria-label": "Page",
    onValueChange: vi.fn(),
    onImageInserted: vi.fn(),
    uploadAttachment,
    discardAttachment,
  };
  const { rerender } = render(<MarkdownInput {...props} value="Original" />);
  fireEvent.drop(screen.getByRole("textbox"), {
    dataTransfer: { files: [new File(["pdf"], "report.pdf", { type: "application/pdf" })] },
  });
  rerender(<MarkdownInput {...props} value="Changed elsewhere" />);
  finish?.(attachment());
  await waitFor(() => expect(discardAttachment).toHaveBeenCalledWith("att-1"));
  expect(props.onValueChange).not.toHaveBeenCalled();
});
