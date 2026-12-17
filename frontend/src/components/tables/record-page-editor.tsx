"use client";

import {
  useEffect,
  useRef,
  useState,
  type ClipboardEvent,
  type DragEvent,
  type KeyboardEvent,
} from "react";
import { useTranslations } from "next-intl";
import {
  Bold,
  Code2,
  GripVertical,
  Heading2,
  ImagePlus,
  Italic,
  Link2,
  List,
  ListOrdered,
  ListTodo,
  Minus,
  Plus,
  Quote,
  Type,
  Video,
} from "lucide-react";
import { MarkdownContent } from "@/components/chat/markdown-content";
import { cn } from "@/lib/utils";
import { discardTableImage } from "@/lib/tables-api";
import { useTableImageUpload } from "@/hooks/use-table-image-upload";
import {
  blockKind,
  isEmptyListItem,
  joinBlocks,
  nextListMarker,
  splitBlocks,
} from "./record-page-blocks";

/**
 * The record page as inline blocks, the way a document page reads: rendered
 * until a block is focused, its Markdown source only while it is the active
 * block. Hovering a block offers + (a new block below, slash menu open) and a
 * drag handle (reorder). Storage stays the one Markdown string.
 */

type SlashItem = {
  key: string;
  icon: typeof Type;
  label: string;
  /** Replacement block text and where the caret lands in it. */
  template?: { text: string; caret: number; thenNewBlock?: boolean };
  media?: "image" | "video";
};

const ACTIVE_STYLE: Record<string, string> = {
  heading: "text-2xl font-semibold leading-snug",
  quote: "border-l-2 pl-4 italic",
  code: "bg-muted/60 rounded-md px-3 py-2 font-mono text-sm",
  list: "leading-7",
  table: "font-mono text-sm",
  text: "leading-7",
  divider: "text-muted-foreground",
  empty: "leading-7",
};

export function RecordPageEditor({
  tableId,
  id,
  label,
  value,
  onChange,
  onCommitValue,
  onCommit,
  disabled,
}: {
  tableId: string;
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  onCommitValue: (value: string) => void;
  onCommit: () => void;
  disabled?: boolean;
}) {
  const t = useTranslations("tables.sheet");
  const tm = useTranslations("tables.markdown");
  const upload = useTableImageUpload(tableId);
  const [blocks, setBlocks] = useState<string[]>(() => splitBlocks(value));
  const [active, setActive] = useState<number | null>(null);
  const [slashForced, setSlashForced] = useState<number | null>(null);
  const [slashIndex, setSlashIndex] = useState(0);
  const [selection, setSelection] = useState<{ start: number; end: number } | null>(null);
  const [dragFrom, setDragFrom] = useState<number | null>(null);
  const [dropAt, setDropAt] = useState<number | null>(null);
  const [fileDrag, setFileDrag] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [uploadFailed, setUploadFailed] = useState(false);
  const emitted = useRef(value);
  const areas = useRef(new Map<number, HTMLTextAreaElement>());
  const fileInput = useRef<HTMLInputElement>(null);
  const mediaAt = useRef<number | null>(null);
  const pendingFocus = useRef<{ index: number; caret: number } | null>(null);

  // Adopt an outside change (a discard, a reload) without clobbering the
  // blocks on screen for a value this editor itself just emitted - an empty
  // block being typed in is not in the stored text yet.
  useEffect(() => {
    if (value !== emitted.current) {
      emitted.current = value;
      setBlocks(splitBlocks(value));
      setActive(null);
    }
  }, [value]);

  useEffect(() => {
    const pending = pendingFocus.current;
    if (!pending) return;
    pendingFocus.current = null;
    const area = areas.current.get(pending.index);
    if (area) {
      area.focus();
      area.setSelectionRange(pending.caret, pending.caret);
    }
  }, [blocks, active]);

  const emit = (next: string[], commit = false) => {
    setBlocks(next);
    const joined = joinBlocks(next);
    emitted.current = joined;
    if (commit) onCommitValue(joined);
    else onChange(joined);
  };

  const focusBlock = (index: number, caret: number) => {
    setActive(index);
    setSelection(null);
    pendingFocus.current = { index, caret };
  };

  const slashItems: SlashItem[] = [
    { key: "text", icon: Type, label: t("bodyBlockText"), template: { text: "", caret: 0 } },
    {
      key: "heading",
      icon: Heading2,
      label: tm("blocks.heading"),
      template: { text: "## ", caret: 3 },
    },
    {
      key: "todo",
      icon: ListTodo,
      label: tm("blocks.todo"),
      template: { text: "- [ ] ", caret: 6 },
    },
    { key: "bullet", icon: List, label: tm("blocks.bullet"), template: { text: "- ", caret: 2 } },
    {
      key: "numbered",
      icon: ListOrdered,
      label: tm("blocks.numbered"),
      template: { text: "1. ", caret: 3 },
    },
    { key: "quote", icon: Quote, label: tm("blocks.quote"), template: { text: "> ", caret: 2 } },
    {
      key: "code",
      icon: Code2,
      label: tm("blocks.code"),
      template: { text: "```\n\n```", caret: 4 },
    },
    {
      key: "divider",
      icon: Minus,
      label: tm("blocks.divider"),
      template: { text: "---", caret: 3, thenNewBlock: true },
    },
    { key: "image", icon: ImagePlus, label: tm("blocks.image"), media: "image" },
    { key: "video", icon: Video, label: tm("blocks.video"), media: "video" },
  ];

  const activeText = active === null ? "" : (blocks[active] ?? "");
  const slashMatch = /^\/([^\s/]*)$/.exec(activeText);
  const slashOpen = !disabled && active !== null && (slashMatch !== null || slashForced === active);
  const slashQuery = (slashMatch?.[1] ?? "").toLowerCase();
  const slashMatches = slashItems.filter(
    (item) => item.key.includes(slashQuery) || item.label.toLowerCase().includes(slashQuery),
  );

  // The block the menu is open on, named by its callers: the menu only
  // exists on the active block, so there is no absent case to guard.
  const chooseSlash = (item: SlashItem, index: number) => {
    setSlashForced(null);
    setSlashIndex(0);
    if (item.media) {
      mediaAt.current = index;
      if (fileInput.current) {
        fileInput.current.accept = item.media === "image" ? "image/*" : "video/mp4,video/webm";
        fileInput.current.click();
      }
      return;
    }
    const template = item.template ?? { text: "", caret: 0 };
    const next = [...blocks];
    next[index] = template.text;
    if (template.thenNewBlock) {
      next.splice(index + 1, 0, "");
      emit(next);
      focusBlock(index + 1, 0);
    } else {
      emit(next);
      focusBlock(index, template.caret);
    }
  };

  const insertMedia = async (files: File[], at: number) => {
    const media = files.filter(
      (file) => file.type.startsWith("image/") || file.type.startsWith("video/"),
    );
    if (!media.length || disabled || uploading) return;
    setUploading(true);
    setUploadFailed(false);
    const completed: { id: string; url: string; video: boolean }[] = [];
    try {
      for (const file of media) {
        if (file.size > 100 * 1024 * 1024) throw new Error("too large");
        const stored = await upload(file);
        completed.push({ ...stored, video: file.type.startsWith("video/") });
      }
      const inserted = completed.map((item) =>
        item.video ? `[${tm("blocks.video")}](${item.url}#t3-video)` : `![](${item.url})`,
      );
      const next = [...blocks];
      const replace = !(next[at] ?? "").trim() || /^\/[^\s/]*$/.test(next[at] ?? "");
      next.splice(replace ? at : at + 1, replace ? 1 : 0, ...inserted, "");
      emit(next, true);
      focusBlock((replace ? at : at + 1) + inserted.length, 0);
    } catch {
      setUploadFailed(true);
      await Promise.allSettled(completed.map((item) => discardTableImage(tableId, item.id)));
    } finally {
      setUploading(false);
    }
  };

  // The toolbar only stands over a selection in the active block, and hands
  // both over, so there is no absent case to guard.
  const wrapSelection = (
    before: string,
    after: string,
    index: number,
    selected: { start: number; end: number },
  ) => {
    const text = blocks[index] ?? "";
    const next = [...blocks];
    next[index] =
      text.slice(0, selected.start) +
      before +
      text.slice(selected.start, selected.end) +
      after +
      text.slice(selected.end);
    emit(next);
    focusBlock(index, selected.end + before.length);
    setSelection(null);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>, index: number) => {
    const area = event.currentTarget;
    const text = blocks[index] ?? "";
    const caret = area.selectionStart;
    if (slashOpen) {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        setSlashIndex(
          (current) =>
            (current + (event.key === "ArrowDown" ? 1 : -1) + slashMatches.length) %
            Math.max(slashMatches.length, 1),
        );
        return;
      }
      if (event.key === "Enter" && slashMatches[slashIndex]) {
        event.preventDefault();
        chooseSlash(slashMatches[slashIndex], index);
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        setSlashForced(null);
        if (slashMatch) {
          const next = [...blocks];
          next[index] = "";
          emit(next);
          focusBlock(index, 0);
        }
        return;
      }
    }
    if ((event.metaKey || event.ctrlKey) && ["b", "i", "k"].includes(event.key.toLowerCase())) {
      event.preventDefault();
      setSelection({ start: area.selectionStart, end: area.selectionEnd });
      const [before, after] =
        event.key.toLowerCase() === "b"
          ? ["**", "**"]
          : event.key.toLowerCase() === "i"
            ? ["_", "_"]
            : ["[", "](https://)"];
      const next = [...blocks];
      next[index] =
        text.slice(0, area.selectionStart) +
        before +
        text.slice(area.selectionStart, area.selectionEnd) +
        after +
        text.slice(area.selectionEnd);
      emit(next);
      focusBlock(index, area.selectionEnd + before.length);
      return;
    }
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      const kind = blockKind(text);
      if (kind === "code" || kind === "table") return;
      const lineStart = text.lastIndexOf("\n", caret - 1) + 1;
      const line = text.slice(lineStart, caret);
      const marker = nextListMarker(line);
      event.preventDefault();
      if (marker && isEmptyListItem(line)) {
        const next = [...blocks];
        next[index] = text.slice(0, lineStart).replace(/\n$/, "");
        next.splice(index + 1, 0, text.slice(caret));
        emit(next);
        focusBlock(index + 1, 0);
        return;
      }
      if (marker && caret === text.length) {
        const next = [...blocks];
        next[index] = `${text}\n${marker}`;
        emit(next);
        focusBlock(index, caret + 1 + marker.length);
        return;
      }
      const next = [...blocks];
      next[index] = text.slice(0, caret);
      next.splice(index + 1, 0, text.slice(caret));
      emit(next);
      focusBlock(index + 1, 0);
      return;
    }
    if (event.key === "Backspace" && caret === 0 && area.selectionEnd === 0 && index > 0) {
      event.preventDefault();
      const previous = blocks[index - 1] ?? "";
      const next = [...blocks];
      next[index - 1] = previous + text;
      next.splice(index, 1);
      emit(next);
      focusBlock(index - 1, previous.length);
      return;
    }
    if (event.key === "ArrowUp" && !text.slice(0, caret).includes("\n") && index > 0) {
      event.preventDefault();
      focusBlock(index - 1, (blocks[index - 1] ?? "").length);
    }
    if (
      event.key === "ArrowDown" &&
      !text.slice(caret).includes("\n") &&
      index < blocks.length - 1
    ) {
      event.preventDefault();
      focusBlock(index + 1, 0);
    }
  };

  const onPaste = (event: ClipboardEvent<HTMLTextAreaElement>, index: number) => {
    const files = Array.from(event.clipboardData.files);
    if (!files.length) return;
    event.preventDefault();
    void insertMedia(files, index);
  };

  const onDrop = (event: DragEvent<HTMLDivElement>) => {
    setFileDrag(false);
    const files = Array.from(event.dataTransfer.files);
    if (files.length) {
      event.preventDefault();
      void insertMedia(files, active ?? blocks.length - 1);
    }
  };

  const toggleTodo = (index: number, occurrence: number) => {
    let seen = -1;
    const next = [...blocks];
    next[index] = (blocks[index] ?? "").replace(/\[([ xX])\]/g, (whole, mark: string) => {
      seen += 1;
      return seen === occurrence ? (mark === " " ? "[x]" : "[ ]") : whole;
    });
    emit(next, true);
  };

  return (
    // Drop target for files dragged onto the page; blocks own keyboard input.
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <div
      className={cn("relative", fileDrag && "ring-ring/40 rounded-md ring-2")}
      onDragOver={(event) => {
        if (event.dataTransfer.types.includes("Files")) {
          event.preventDefault();
          setFileDrag(true);
        }
      }}
      onDragLeave={() => setFileDrag(false)}
      onDrop={onDrop}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
          setActive(null);
          setSlashForced(null);
          setSelection(null);
          onCommit();
        }
      }}
    >
      <input
        ref={fileInput}
        type="file"
        multiple
        className="hidden"
        aria-label={tm("blocks.image")}
        onChange={(event) => {
          const files = Array.from(event.target.files ?? []);
          event.target.value = "";
          void insertMedia(files, mediaAt.current ?? blocks.length - 1);
        }}
      />
      {blocks.map((block, index) => {
        const isActive = active === index && !disabled;
        const kind = blockKind(block);
        return (
          // Drop target for reordering blocks by their drag handle.
          // eslint-disable-next-line jsx-a11y/no-static-element-interactions
          <div
            key={index}
            className={cn(
              "group/block relative flex items-start",
              dropAt === index && dragFrom !== null && "border-primary border-t-2",
            )}
            onDragOver={(event) => {
              if (dragFrom !== null) {
                event.preventDefault();
                setDropAt(index);
              }
            }}
            onDrop={(event) => {
              if (dragFrom === null) return;
              event.preventDefault();
              event.stopPropagation();
              const next = [...blocks];
              const [moved] = next.splice(dragFrom, 1);
              next.splice(index > dragFrom ? index - 1 : index, 0, moved ?? "");
              setDragFrom(null);
              setDropAt(null);
              emit(next, true);
            }}
          >
            {!disabled && (
              <div className="flex w-12 shrink-0 items-center justify-end gap-0.5 pt-1 pr-1 opacity-0 transition-opacity group-hover/block:opacity-100 focus-within:opacity-100">
                <button
                  type="button"
                  aria-label={t("bodyAddBlock")}
                  title={t("bodyAddBlock")}
                  className="text-muted-foreground hover:bg-accent hover:text-foreground rounded p-0.5"
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => {
                    const next = [...blocks];
                    next.splice(index + 1, 0, "");
                    emit(next);
                    setSlashForced(index + 1);
                    setSlashIndex(0);
                    focusBlock(index + 1, 0);
                  }}
                >
                  <Plus className="size-4" aria-hidden />
                </button>
                <button
                  type="button"
                  draggable
                  aria-label={t("bodyDragBlock")}
                  title={t("bodyDragBlock")}
                  className="text-muted-foreground hover:bg-accent hover:text-foreground cursor-grab rounded p-0.5 active:cursor-grabbing"
                  onDragStart={(event) => {
                    setDragFrom(index);
                    event.dataTransfer.effectAllowed = "move";
                    event.dataTransfer.setData("text/plain", String(index));
                  }}
                  onDragEnd={() => {
                    setDragFrom(null);
                    setDropAt(null);
                  }}
                >
                  <GripVertical className="size-4" aria-hidden />
                </button>
              </div>
            )}
            <div className={cn("relative min-w-0 flex-1", disabled && "pl-12")}>
              {isActive ? (
                <>
                  {selection && selection.end > selection.start && (
                    <div className="bg-popover absolute -top-9 left-0 z-30 flex items-center gap-0.5 rounded-lg border p-1 shadow-lg">
                      {[
                        { key: "bold", icon: Bold, before: "**", after: "**" },
                        { key: "italic", icon: Italic, before: "_", after: "_" },
                        { key: "code", icon: Code2, before: "`", after: "`" },
                        { key: "link", icon: Link2, before: "[", after: "](https://)" },
                      ].map(({ key, icon: Icon, before, after }) => (
                        <button
                          key={key}
                          type="button"
                          aria-label={key === "code" ? tm("blocks.code") : tm(key)}
                          title={key === "code" ? tm("blocks.code") : tm(key)}
                          className="hover:bg-accent rounded p-1.5"
                          onMouseDown={(event) => event.preventDefault()}
                          onClick={() => wrapSelection(before, after, index, selection)}
                        >
                          <Icon className="size-4" aria-hidden />
                        </button>
                      ))}
                    </div>
                  )}
                  <textarea
                    ref={(element) => {
                      if (element) {
                        areas.current.set(index, element);
                        element.style.height = "auto";
                        element.style.height = `${element.scrollHeight}px`;
                      } else areas.current.delete(index);
                    }}
                    id={`${id}-block-${index}`}
                    aria-label={label}
                    value={block}
                    rows={1}
                    maxLength={100000}
                    spellCheck
                    placeholder={kind === "empty" ? t("bodyPlaceholder") : undefined}
                    className={cn(
                      "placeholder:text-muted-foreground/60 w-full resize-none overflow-hidden bg-transparent py-1 text-base outline-none",
                      ACTIVE_STYLE[kind],
                    )}
                    onChange={(event) => {
                      const next = [...blocks];
                      next[index] = event.target.value;
                      setSlashIndex(0);
                      emit(next);
                    }}
                    onSelect={(event) =>
                      setSelection({
                        start: event.currentTarget.selectionStart,
                        end: event.currentTarget.selectionEnd,
                      })
                    }
                    onKeyDown={(event) => onKeyDown(event, index)}
                    onPaste={(event) => onPaste(event, index)}
                  />
                  {slashOpen && (
                    <div
                      role="listbox"
                      aria-label={tm("insertBlock")}
                      className="bg-popover absolute top-full left-0 z-30 max-h-72 w-64 overflow-y-auto rounded-xl border p-1.5 shadow-lg"
                    >
                      <p className="text-muted-foreground px-2 py-1.5 text-xs">
                        {tm("insertBlock")}
                      </p>
                      {slashMatches.map((item, itemIndex) => (
                        <button
                          key={item.key}
                          type="button"
                          role="option"
                          aria-selected={slashIndex === itemIndex}
                          className={cn(
                            "flex w-full items-center gap-2.5 rounded-md px-3 py-2 text-left text-sm",
                            slashIndex === itemIndex ? "bg-accent" : "hover:bg-accent",
                          )}
                          onMouseDown={(event) => event.preventDefault()}
                          onMouseEnter={() => setSlashIndex(itemIndex)}
                          onClick={() => chooseSlash(item, index)}
                        >
                          <item.icon
                            className="text-muted-foreground size-4 shrink-0"
                            aria-hidden
                          />
                          {item.label}
                        </button>
                      ))}
                      {!slashMatches.length && (
                        <p className="text-muted-foreground px-3 py-2 text-sm">{tm("noBlocks")}</p>
                      )}
                    </div>
                  )}
                </>
              ) : (
                // A rendered block: click or Enter opens it for editing.
                // eslint-disable-next-line jsx-a11y/no-static-element-interactions
                <div
                  role={disabled ? undefined : "button"}
                  tabIndex={disabled ? undefined : 0}
                  className={cn(
                    "min-h-8 py-1 text-base",
                    !disabled && "cursor-text rounded-sm",
                    kind === "empty" && "text-muted-foreground/60",
                  )}
                  onClick={(event) => {
                    if (disabled) return;
                    const target = event.target as HTMLElement;
                    if (target.closest("a, video, button")) return;
                    const checkbox = target.closest('input[type="checkbox"]');
                    if (checkbox) {
                      const boxes = Array.from(
                        event.currentTarget.querySelectorAll('input[type="checkbox"]'),
                      );
                      toggleTodo(index, boxes.indexOf(checkbox as HTMLInputElement));
                      return;
                    }
                    focusBlock(index, block.length);
                  }}
                  onKeyDown={(event) => {
                    if (!disabled && (event.key === "Enter" || event.key === "F2")) {
                      event.preventDefault();
                      focusBlock(index, block.length);
                    }
                  }}
                >
                  {kind === "empty" ? (
                    disabled ? null : (
                      <span>{t("bodyPlaceholder")}</span>
                    )
                  ) : (
                    <MarkdownContent content={block} documentMedia />
                  )}
                </div>
              )}
            </div>
          </div>
        );
      })}
      {uploading && (
        <p role="status" className="text-muted-foreground py-1 pl-12 text-xs">
          {t("bodyUploading")}
        </p>
      )}
      {uploadFailed && (
        <p role="alert" className="text-destructive py-1 pl-12 text-xs">
          {t("bodyUploadError")}
        </p>
      )}
    </div>
  );
}
