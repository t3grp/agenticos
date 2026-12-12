"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { AlertTriangle } from "lucide-react";
import { toast } from "sonner";
import { Button, Label } from "@/components/ui";
import { isRevisionConflict } from "@/hooks/use-record-mutation";
import { getErrorMessage } from "@/lib/api-error";
import {
  discardRecordBodyAttachment,
  discardRecordBodyImage,
  getRecordBody,
  getRecordBodyHistoryEntry,
  listRecordBodyHistory,
  restoreRecordBody,
  updateRecordBody,
  uploadRecordBodyAttachment,
  uploadRecordBodyImage,
} from "@/lib/tables-api";
import type { RecordBodyHistoryEntry } from "@/types/tables";
import { MarkdownCellEditor } from "./markdown-cell-editor";

/**
 * The record's page: free-form Markdown below its fields, on every table.
 *
 * Loaded on its own endpoint when the sheet opens - list payloads never carry
 * it - and autosaved, debounced, against its own body revision; blur and
 * unmount flush. A refused write keeps the draft on screen and pauses
 * autosave: a conflict offers saving the local text over the latest revision
 * or discarding it, never a silent overwrite either way. Page images and
 * attachments upload under the record's authority, so a record-grant writer
 * can paste one; an insert commits at once, like an image.
 */
export function RecordBodySection({
  tableId,
  recordId,
  canEdit,
}: {
  tableId: string;
  recordId: string;
  canEdit: boolean;
}) {
  const t = useTranslations("tables.sheet");
  const tErrors = useTranslations("errors");
  const [draft, setDraft] = useState<string | null>(null);
  const [saved, setSaved] = useState("");
  const [revision, setRevision] = useState(0);
  const [writable, setWritable] = useState(false);
  const [conflicted, setConflicted] = useState(false);
  const [failed, setFailed] = useState(false);
  const [saving, setSaving] = useState(false);
  const [history, setHistory] = useState<RecordBodyHistoryEntry[] | null>(null);
  const [preview, setPreview] = useState<{ revision: number; text: string } | null>(null);
  // Writes queue behind each other so a blur commit and a paste-image commit
  // cannot race on the same expected revision.
  const queue = useRef<Promise<void>>(Promise.resolve());
  const state = useRef({ draft, saved, revision, conflicted, failed });
  state.current = { draft, saved, revision, conflicted, failed };

  useEffect(() => {
    let active = true;
    getRecordBody(tableId, recordId).then(
      (body) => {
        if (!active) return;
        setDraft(body.body_markdown ?? "");
        setSaved(body.body_markdown ?? "");
        setRevision(body.body_revision ?? 0);
        setWritable(body.access === "write");
      },
      (error: unknown) => {
        if (active) toast.error(getErrorMessage(error, tErrors));
      },
    );
    return () => {
      active = false;
    };
    // tErrors identity is stable per locale; the fetch is per record.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tableId, recordId]);

  const commit = useCallback(
    (next: string, notify = true) => {
      queue.current = queue.current.then(async () => {
        const current = state.current;
        if (next === current.saved || current.conflicted) return;
        setSaving(true);
        try {
          const body = await updateRecordBody(tableId, recordId, {
            body_markdown: next,
            expected_revision: current.revision,
          });
          setSaved(body.body_markdown);
          setRevision(body.body_revision);
          // A queued write may run before the next render; keep the ref current.
          state.current = {
            ...state.current,
            saved: body.body_markdown,
            revision: body.body_revision,
            conflicted: false,
            failed: false,
          };
          setConflicted(false);
          setFailed(false);
          // The editor may hold newer text typed while this write flew; only
          // adopt the server's copy when it is still the draft on screen.
          if (state.current.draft === next) setDraft(body.body_markdown);
        } catch (error) {
          if (isRevisionConflict(error)) setConflicted(true);
          else {
            setFailed(true);
            if (notify) toast.error(getErrorMessage(error, tErrors));
          }
        } finally {
          setSaving(false);
        }
      });
      return queue.current;
    },
    [tableId, recordId, tErrors],
  );

  const keepMine = useCallback(async () => {
    const latest = await getRecordBody(tableId, recordId).catch((error: unknown) => {
      toast.error(getErrorMessage(error, tErrors));
      return null;
    });
    if (!latest) return;
    setRevision(latest.body_revision);
    setSaved(latest.body_markdown);
    setConflicted(false);
    setFailed(false);
    state.current = {
      ...state.current,
      saved: latest.body_markdown,
      revision: latest.body_revision,
      conflicted: false,
      failed: false,
    };
    if (state.current.draft !== null) void commit(state.current.draft);
  }, [tableId, recordId, commit, tErrors]);

  const discardMine = useCallback(async () => {
    const latest = await getRecordBody(tableId, recordId).catch((error: unknown) => {
      toast.error(getErrorMessage(error, tErrors));
      return null;
    });
    if (!latest) return;
    setDraft(latest.body_markdown);
    setSaved(latest.body_markdown);
    setRevision(latest.body_revision);
    setConflicted(false);
    setFailed(false);
  }, [tableId, recordId, tErrors]);

  const toggleHistory = useCallback(async () => {
    if (history !== null) {
      setHistory(null);
      setPreview(null);
      return;
    }
    try {
      const list = await listRecordBodyHistory(tableId, recordId);
      setHistory(list.entries);
    } catch (error) {
      toast.error(getErrorMessage(error, tErrors));
    }
  }, [history, tableId, recordId, tErrors]);

  const showPreview = useCallback(
    async (bodyRevision: number) => {
      try {
        const entry = await getRecordBodyHistoryEntry(tableId, recordId, bodyRevision);
        setPreview({ revision: entry.body_revision, text: entry.body_markdown });
      } catch (error) {
        toast.error(getErrorMessage(error, tErrors));
      }
    },
    [tableId, recordId, tErrors],
  );

  const restore = useCallback(
    async (bodyRevision: number) => {
      try {
        const body = await restoreRecordBody(
          tableId,
          recordId,
          bodyRevision,
          state.current.revision,
        );
        setDraft(body.body_markdown);
        setSaved(body.body_markdown);
        setRevision(body.body_revision);
        state.current = {
          ...state.current,
          draft: body.body_markdown,
          saved: body.body_markdown,
          revision: body.body_revision,
          conflicted: false,
          failed: false,
        };
        setHistory(null);
        setPreview(null);
        toast.success(t("bodyHistoryRestored"));
      } catch (error) {
        if (isRevisionConflict(error)) setConflicted(true);
        else toast.error(getErrorMessage(error, tErrors));
      }
    },
    [tableId, recordId, t, tErrors],
  );

  const disabled = !canEdit || !writable;
  const dirty = draft !== null && draft !== saved;

  // Debounced autosave. A conflict or a failure pauses it until the person
  // resolves the conflict or edits again; typing after a failure retries.
  useEffect(() => {
    if (disabled || !dirty || conflicted || draft === null) return;
    const timer = setTimeout(() => void commit(draft, false), 800);
    return () => clearTimeout(timer);
  }, [draft, saved, disabled, dirty, conflicted, commit]);

  // Flush a pending edit when the sheet closes or switches record.
  const commitRef = useRef(commit);
  commitRef.current = commit;
  useEffect(
    () => () => {
      const current = state.current;
      if (current.draft !== null && current.draft !== current.saved && !current.conflicted)
        void commitRef.current(current.draft, false);
    },
    [tableId, recordId],
  );
  return (
    <div className="space-y-2 border-t pt-6">
      <div className="flex items-center justify-between">
        <Label htmlFor={`record-body-${recordId}`}>{t("body")}</Label>
        <Button
          type="button"
          variant="link"
          size="sm"
          className="h-auto p-0 text-xs"
          onClick={() => void toggleHistory()}
        >
          {history !== null ? t("bodyHistoryClose") : t("bodyHistory")}
        </Button>
      </div>
      {history !== null && (
        <div className="space-y-1.5 rounded-md border p-2">
          {history.length === 0 ? (
            <p className="text-muted-foreground text-xs">{t("bodyHistoryEmpty")}</p>
          ) : (
            history.map((entry) => (
              <div key={entry.body_revision} className="space-y-1">
                <div className="flex items-center justify-between">
                  <Button
                    type="button"
                    variant="link"
                    size="sm"
                    className="h-auto p-0 text-xs"
                    onClick={() => void showPreview(entry.body_revision)}
                  >
                    {t("bodyHistoryRevision", { revision: entry.body_revision })}
                  </Button>
                  <span className="text-muted-foreground text-xs">
                    {new Date(entry.created_at).toLocaleString()}
                  </span>
                </div>
                {preview?.revision === entry.body_revision && (
                  <>
                    <pre className="max-h-48 overflow-auto rounded bg-muted p-2 text-xs whitespace-pre-wrap">
                      {preview.text}
                    </pre>
                    {!disabled && !dirty && !conflicted && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() => void restore(entry.body_revision)}
                      >
                        {t("bodyHistoryRestore")}
                      </Button>
                    )}
                  </>
                )}
              </div>
            ))
          )}
        </div>
      )}
      {draft === null ? (
        <p className="text-muted-foreground text-sm">{t("bodyLoading")}</p>
      ) : (
        <>
          {!draft.trim() && !disabled && (
            <p className="text-muted-foreground text-sm">{t("bodyPrompt")}</p>
          )}
          <MarkdownCellEditor
            tableId={tableId}
            showMetadata={false}
            id={`record-body-${recordId}`}
            label={t("body")}
            value={draft}
            onChange={(next) => {
              setDraft(next);
              setFailed(false);
            }}
            uploadImage={(file) => uploadRecordBodyImage(tableId, recordId, file)}
            discardImage={(mediaId) => discardRecordBodyImage(tableId, recordId, mediaId)}
            uploadAttachment={(file) => uploadRecordBodyAttachment(tableId, recordId, file)}
            discardAttachment={(attachmentId) =>
              discardRecordBodyAttachment(tableId, recordId, attachmentId)
            }
            onCommitValue={(next) => {
              setDraft(next);
              void commit(next);
            }}
            onCommit={() => {
              if (state.current.draft !== null) void commit(state.current.draft);
            }}
            disabled={disabled}
          />
          {!disabled && !conflicted && (
            <p role="status" className="text-muted-foreground text-xs">
              {saving
                ? t("bodySaving")
                : dirty
                  ? t("bodyUnsaved")
                  : t("bodySaved")}
            </p>
          )}
          {conflicted && (
            <div className="bg-destructive/10 text-destructive space-y-1.5 rounded-md p-2 text-xs">
              <div className="flex items-center gap-1.5">
                <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                <span>{t("bodyConflict")}</span>
              </div>
              <div className="flex gap-2">
                <Button
                  type="button"
                  variant="link"
                  size="sm"
                  className="h-auto p-0 text-xs"
                  onClick={() => void keepMine()}
                >
                  {t("bodyKeepMine")}
                </Button>
                <Button
                  type="button"
                  variant="link"
                  size="sm"
                  className="h-auto p-0 text-xs"
                  onClick={() => void discardMine()}
                >
                  {t("bodyDiscardMine")}
                </Button>
              </div>
            </div>
          )}
          {failed && !conflicted && (
            <p className="text-destructive text-xs">{t("bodySaveFailed")}</p>
          )}
        </>
      )}
    </div>
  );
}
