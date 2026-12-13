"use client";

import { useRef, useState } from "react";
import { Paperclip, X } from "lucide-react";
import { useTranslations } from "next-intl";

import { uploadRecordFile } from "@/lib/tables-api";
import type { ColumnDef, RecordFileRead } from "@/types/tables";

/**
 * A file column's cell: the files it names, each a permission-checked
 * download, and an attach control. Uploading stores the bytes against the
 * record first; naming the returned id in the cell is the caller's normal
 * record update, so history and conflicts stay the record write's.
 * Removing a file here removes the reference; the bytes are discarded
 * through the API or die with the record.
 */
export function FileCell({
  id,
  tableId,
  recordId,
  column,
  value,
  files,
  onChange,
  disabled,
}: {
  id: string;
  tableId?: string;
  recordId?: string;
  column: ColumnDef;
  value: string[];
  files: RecordFileRead[];
  onChange: (value: string[] | null) => void;
  disabled?: boolean;
}) {
  const t = useTranslations("tables.cells");
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const limit = column.file_limit ?? 10;
  const byId = new Map(files.map((file) => [file.id, file]));

  const attach = async (chosen: FileList | null) => {
    if (!chosen?.length || !tableId || !recordId) return;
    setBusy(true);
    setFailed(false);
    try {
      const uploaded: string[] = [];
      for (const file of Array.from(chosen)) {
        uploaded.push((await uploadRecordFile(tableId, recordId, column.id, file)).id);
      }
      const next = limit === 1 ? uploaded.slice(-1) : [...value, ...uploaded].slice(0, limit);
      onChange(next.length ? next : null);
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
      if (input.current) input.current.value = "";
    }
  };

  return (
    <div id={id} className="space-y-1 py-1">
      {value.map((fileId) => {
        const file = byId.get(fileId);
        return (
          <div key={fileId} className="flex items-center gap-1.5 text-sm">
            <Paperclip aria-hidden="true" className="text-muted-foreground size-3.5 shrink-0" />
            {file ? (
              <a className="min-w-0 truncate underline-offset-2 hover:underline" href={file.url}>
                {file.filename}
              </a>
            ) : (
              <span className="text-muted-foreground min-w-0 truncate">{t("fileUnavailable")}</span>
            )}
            {!disabled && (
              <button
                type="button"
                aria-label={t("removeFile", { filename: file?.filename ?? fileId })}
                className="text-muted-foreground rounded-sm p-0.5 hover:text-destructive focus-visible:outline-2"
                onClick={() => {
                  const next = value.filter((item) => item !== fileId);
                  onChange(next.length ? next : null);
                }}
              >
                <X aria-hidden="true" className="size-3.5" />
              </button>
            )}
          </div>
        );
      })}
      {!disabled &&
        (tableId && recordId ? (
          <>
            <input
              ref={input}
              type="file"
              accept={
                column.file_allowed_extensions?.length
                  ? column.file_allowed_extensions.map((ext) => `.${ext}`).join(",")
                  : undefined
              }
              multiple={limit > 1}
              className="hidden"
              onChange={(event) => void attach(event.target.files)}
            />
            <button
              type="button"
              disabled={busy || value.length >= limit}
              className="text-muted-foreground text-sm underline-offset-2 hover:underline disabled:opacity-50"
              onClick={() => input.current?.click()}
            >
              {busy ? t("attachingFile") : t("attachFile")}
            </button>
          </>
        ) : (
          <p className="text-muted-foreground text-sm">{t("saveRecordFirst")}</p>
        ))}
      {failed && <p className="text-destructive text-xs">{t("attachFileFailed")}</p>}
    </div>
  );
}
