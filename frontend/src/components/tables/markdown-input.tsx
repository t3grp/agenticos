"use client";

import {
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
  type ComponentProps,
  type Ref,
} from "react";
import {
  ListTodo,
  Heading2,
  List,
  ListOrdered,
  Quote,
  Code2,
  Minus,
  ImagePlus,
  Video,
  Link2,
  Paperclip,
} from "lucide-react";
import { TableIcon as Table2 } from "@/components/icons/product-icons";
import { useTranslations } from "next-intl";
import { Textarea } from "@/components/ui";
import { discardTableImage, type RecordBodyAttachment } from "@/lib/tables-api";
import { markdownCaret } from "./markdown-caret";
import { useTableImageUpload } from "@/hooks/use-table-image-upload";

const BLOCKS = [
  { key: "todo", icon: ListTodo, body: "- [ ] " },
  { key: "heading", icon: Heading2, body: "## " },
  { key: "bullet", icon: List, body: "- " },
  { key: "numbered", icon: ListOrdered, body: "1. " },
  { key: "quote", icon: Quote, body: "> " },
  { key: "code", icon: Code2, body: "```\n\n```" },
  { key: "divider", icon: Minus, body: "\n---\n" },
  { key: "table", icon: Table2, body: "| Column | Column |\n| --- | --- |\n|  |  |\n" },
  { key: "image", icon: ImagePlus, body: "![](https://)" },
  { key: "video", icon: Video, body: "[Video](https://example.com/video.mp4)" },
  { key: "file", icon: Paperclip, body: "[File](https://)" },
  { key: "link", icon: Link2, body: "[](https://)" },
] as const;

const IMAGE_CAP = 5 * 1024 * 1024;
const ATTACHMENT_CAP = 50 * 1024 * 1024;
/** The attachment types the page accepts; images keep their own route and cap. */
const ATTACHMENT_ACCEPT =
  ".mp4,.webm,.mp3,.wav,.m4a,.ogg,.pdf,.txt,.md,.csv,.docx,.xlsx,.pptx,.doc,.xls,.ppt,.odt,.ods,.odp,.zip";
const VIDEO_ACCEPT = ".mp4,.webm,video/mp4,video/webm";
const ATTACH_ACCEPT = `image/png,image/jpeg,image/gif,image/webp,${ATTACHMENT_ACCEPT}`;

/** A filename is a link label: brackets and backslashes in it are not syntax. */
function escapeLabel(filename: string): string {
  return filename.replace(/[\r\n]+/g, " ").replace(/([\\[\]])/g, "\\$1");
}

export interface MarkdownInputHandle {
  /** Open the file picker at the caret, for a toolbar outside the input. */
  openAttachmentPicker: () => void;
}

type Slash = { start: number; end: number; query: string };

/** Only a slash at the start of a line is a command, never one inside a URL. */
function slashAt(value: string, caret: number): Slash | null {
  const start = value.lastIndexOf("\n", caret - 1) + 1;
  const match = /^\s*\/([^/\n]*)$/.exec(value.slice(start, caret));
  return match ? { start, end: caret, query: match[1] ?? "" } : null;
}

export function MarkdownInput({
  value,
  onValueChange,
  onImageInserted,
  tableId,
  uploadImage,
  discardImage,
  uploadAttachment,
  discardAttachment,
  ref,
  ...props
}: Omit<ComponentProps<typeof Textarea>, "value" | "onChange" | "ref"> & {
  value: string;
  onValueChange: (value: string) => void;
  onImageInserted: (value: string) => void;
  tableId?: string;
  /** Record-scoped upload/discard, where table edit is not the authority. */
  uploadImage?: (file: File) => Promise<{ id: string; url: string }>;
  discardImage?: (mediaId: string) => Promise<void>;
  /**
   * Opt-in page attachments (video, audio, files). Only the record page
   * passes these; rich-text cells keep paste/drop/slash image-only.
   */
  uploadAttachment?: (file: File) => Promise<RecordBodyAttachment>;
  discardAttachment?: (attachmentId: string) => Promise<void>;
  ref?: Ref<MarkdownInputHandle>;
}) {
  const t = useTranslations("tables.markdown");
  const [slash, setSlash] = useState<Slash | null>(null);
  const [active, setActive] = useState(0);
  const [position, setPosition] = useState({ top: 56, left: 16 });
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const pickerRange = useRef<{ start: number; end: number } | null>(null);
  const attachments = uploadAttachment !== undefined;
  const tableUpload = useTableImageUpload(tableId);
  const upload = uploadImage ?? tableUpload;
  const current = useRef({ value, onValueChange, onImageInserted });
  useLayoutEffect(() => {
    current.current = { value, onValueChange, onImageInserted };
  }, [value, onValueChange, onImageInserted]);
  const matches = BLOCKS.filter(
    (block) =>
      (attachments || block.key !== "file") &&
      `${block.key} ${t(`blocks.${block.key}`)}`
        .toLowerCase()
        .includes(slash?.query.toLowerCase() ?? ""),
  );
  useLayoutEffect(() => {
    if (!slash) return;
    document.getElementById(`${props.id}-block-${active}`)?.scrollIntoView?.({ block: "nearest" });
  }, [active, slash, props.id]);
  const updateSlash = (text: string, caret: number) => {
    const next = slashAt(text, caret);
    setSlash(next);
    if (next && input.current) {
      const point = markdownCaret(input.current);
      setPosition({
        left: Math.max(8, Math.min(point.left, input.current.clientWidth - 272)),
        top: Math.max(8, Math.min(point.top, input.current.clientHeight - 120)),
      });
    }
    setActive(0);
  };
  const insertBlock = (body: string, at: Slash) => {
    onValueChange(value.slice(0, at.start) + body + value.slice(at.end));
    const caret = at.start + body.length;
    setSlash(null);
    requestAnimationFrame(() => {
      input.current?.focus();
      input.current?.setSelectionRange(caret, caret);
    });
  };
  const insertFiles = async (
    files: File[],
    element: HTMLTextAreaElement,
    start: number,
    end: number,
  ) => {
    if (!files.length || props.disabled || props.readOnly || uploading) return;
    setSlash(null);
    setError(false);
    const isImage = (file: File) => file.type.startsWith("image/");
    if (
      files.some(
        (file) =>
          (isImage(file) && (!tableId && !uploadImage)) ||
          (!isImage(file) && !uploadAttachment) ||
          file.size > (isImage(file) ? IMAGE_CAP : ATTACHMENT_CAP),
      )
    ) {
      setError(true);
      return;
    }
    setUploading(true);
    const completed: { markdown: string; discard: (() => Promise<void>) | null }[] = [];
    let committed = false;
    try {
      for (const file of files) {
        if (isImage(file)) {
          const image = await upload(file);
          const discard =
            discardImage ??
            (tableId ? (mediaId: string) => discardTableImage(tableId, mediaId) : null);
          completed.push({
            markdown: `![](${image.url})`,
            discard: discard ? () => discard(image.id) : null,
          });
        } else {
          const attachment = await uploadAttachment!(file);
          completed.push({
            markdown:
              `[${escapeLabel(attachment.filename || file.name)}]` +
              `(${attachment.url} "${attachment.kind}")`,
            discard: discardAttachment ? () => discardAttachment(attachment.id) : null,
          });
        }
      }
      // A navigation/unmount while uploading must not edit a different record.
      if (!element.isConnected || current.current.value !== value) return;
      const text = completed.map((item) => item.markdown).join("\n\n");
      const next = value.slice(0, start) + text + value.slice(end);
      current.current.onValueChange(next);
      current.current.onImageInserted(next);
      committed = true;
      requestAnimationFrame(() => {
        if (document.activeElement === element)
          element.setSelectionRange(start + text.length, start + text.length);
      });
    } catch {
      setError(true);
    } finally {
      if (!committed) {
        const cleanup = await Promise.allSettled(
          completed.flatMap((item) => (item.discard ? [item.discard()] : [])),
        );
        if (cleanup.some((result) => result.status === "rejected")) setError(true);
      }
      setUploading(false);
    }
  };
  const openPicker = (accept: string, start: number, end: number) => {
    if (!attachments || props.disabled || props.readOnly || uploading || !picker.current) return;
    pickerRange.current = { start, end };
    picker.current.accept = accept;
    picker.current.click();
  };
  useImperativeHandle(ref, () => ({
    openAttachmentPicker: () => {
      const element = input.current;
      openPicker(
        ATTACH_ACCEPT,
        element?.selectionStart ?? value.length,
        element?.selectionEnd ?? value.length,
      );
    },
  }));
  /** With attachments the video/file blocks pick a file; without, the placeholder. */
  const chooseBlock = (block: (typeof BLOCKS)[number], at: Slash) => {
    if (attachments && (block.key === "video" || block.key === "file")) {
      setSlash(null);
      openPicker(block.key === "video" ? VIDEO_ACCEPT : ATTACHMENT_ACCEPT, at.start, at.end);
      return;
    }
    insertBlock(block.body, at);
  };
  /** Paste/drop take non-images only where attachments are opted in. */
  const takeFiles = (files: FileList) =>
    Array.from(files).filter((file) => attachments || file.type.startsWith("image/"));
  return (
    <div className="relative flex min-h-0 flex-1 flex-col">
      <Textarea
        {...props}
        ref={input}
        value={value}
        readOnly={props.readOnly || uploading}
        aria-controls={slash ? `${props.id}-blocks` : undefined}
        aria-autocomplete="list"
        aria-activedescendant={slash && matches.length ? `${props.id}-block-${active}` : undefined}
        onChange={(event) => {
          onValueChange(event.target.value);
          updateSlash(event.target.value, event.target.selectionStart);
        }}
        onScroll={() => setSlash(null)}
        onBlur={() => setSlash(null)}
        onClick={(event) => updateSlash(value, event.currentTarget.selectionStart)}
        onKeyDown={(event) => {
          if (!slash) return;
          if (event.key === "Escape") {
            event.preventDefault();
            event.stopPropagation();
            setSlash(null);
          } else if (matches.length && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
            event.preventDefault();
            setActive(
              (index) =>
                (index + (event.key === "ArrowDown" ? 1 : -1) + matches.length) % matches.length,
            );
          } else if (event.key === "Enter" && !event.nativeEvent.isComposing && matches[active]) {
            event.preventDefault();
            chooseBlock(matches[active], slash);
          }
        }}
        onPaste={(event) => {
          const files = takeFiles(event.clipboardData.files);
          if (!files.length || props.disabled || props.readOnly || uploading) return;
          event.preventDefault();
          const element = event.currentTarget;
          void insertFiles(files, element, element.selectionStart, element.selectionEnd);
        }}
        onDragOver={(event) => {
          if (Array.from(event.dataTransfer.items).some((item) => item.kind === "file"))
            event.preventDefault();
        }}
        onDrop={(event) => {
          const files = takeFiles(event.dataTransfer.files);
          if (!files.length || props.disabled || props.readOnly || uploading) return;
          event.preventDefault();
          const element = event.currentTarget;
          element.focus();
          void insertFiles(files, element, element.selectionStart, element.selectionEnd);
        }}
      />
      {attachments && (
        <input
          ref={picker}
          type="file"
          multiple
          hidden
          tabIndex={-1}
          aria-label={t("attach")}
          onChange={(event) => {
            const files = Array.from(event.target.files ?? []);
            event.target.value = "";
            const element = input.current;
            const range = pickerRange.current;
            if (!files.length || !element || !range) return;
            element.focus();
            void insertFiles(files, element, range.start, range.end);
          }}
        />
      )}
      {uploading && (
        <p role="status" className="text-muted-foreground px-6 py-2 text-xs">
          {t("uploading")}
        </p>
      )}
      {error && (
        <p role="alert" className="text-destructive px-6 py-2 text-xs">
          {t("uploadError")}
        </p>
      )}
      {slash && (
        <div
          id={`${props.id}-blocks`}
          role="listbox"
          aria-label={t("insertBlock")}
          style={position}
          className="bg-popover absolute z-20 max-h-72 w-64 overflow-y-auto rounded-xl border p-1.5 shadow-lg"
        >
          <p className="text-muted-foreground px-2 py-1.5 text-xs">{t("insertBlock")}</p>
          {matches.map((block, index) => {
            const { key, icon: Icon } = block;
            return (
              <div
                key={key}
                id={`${props.id}-block-${index}`}
                role="option"
                aria-selected={active === index}
              >
                <button
                  type="button"
                  tabIndex={-1}
                  className={`flex w-full items-center gap-2.5 rounded-md px-3 py-2 text-left text-sm ${active === index ? "bg-accent" : "hover:bg-accent"}`}
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => chooseBlock(block, slash)}
                >
                  <Icon className="text-muted-foreground size-4 shrink-0" aria-hidden />
                  {t(`blocks.${key}`)}
                </button>
              </div>
            );
          })}
          {!matches.length && (
            <p className="text-muted-foreground px-3 py-2 text-sm">{t("noBlocks")}</p>
          )}
        </div>
      )}
    </div>
  );
}
