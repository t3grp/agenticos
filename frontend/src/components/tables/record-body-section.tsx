"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { AlertTriangle } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui";
import { isRevisionConflict } from "@/hooks/use-record-mutation";
import { getErrorMessage } from "@/lib/api-error";
import { getRecordBody, updateRecordBody } from "@/lib/tables-api";
import { RecordPageEditor } from "./record-page-editor";

/**
 * The record's page: free-form Markdown below its fields, on every table.
 *
 * Loaded on its own endpoint when the sheet opens - list payloads never carry
 * it - and committed on blur like a `rich_text` field, against its own body
 * revision. A refused write keeps the draft on screen: a conflict offers
 * saving the local text over the latest revision or discarding it, never a
 * silent overwrite either way.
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
  const [saveState, setSaveState] = useState<"idle" | "saving" | "saved">("idle");
  const autosave = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Writes queue behind each other so a blur commit and a paste-image commit
  // cannot race on the same expected revision.
  const queue = useRef<Promise<void>>(Promise.resolve());
  const state = useRef({ draft, saved, revision });
  useEffect(() => {
    state.current = { draft, saved, revision };
  }, [draft, saved, revision]);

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
    (next: string) => {
      queue.current = queue.current.then(async () => {
        const current = state.current;
        if (next === current.saved) return;
        setSaveState("saving");
        try {
          const body = await updateRecordBody(tableId, recordId, {
            body_markdown: next,
            expected_revision: current.revision,
          });
          setSaved(body.body_markdown);
          setRevision(body.body_revision);
          state.current = {
            ...state.current,
            saved: body.body_markdown,
            revision: body.body_revision,
          };
          setSaveState(state.current.draft === body.body_markdown ? "saved" : "idle");
          setConflicted(false);
          setFailed(false);
          // The editor may hold newer text typed while this write flew; only
          // adopt the server's copy when it is still the draft on screen.
          if (state.current.draft === next) setDraft(body.body_markdown);
        } catch (error) {
          setSaveState("idle");
          if (isRevisionConflict(error)) setConflicted(true);
          else {
            setFailed(true);
            toast.error(getErrorMessage(error, tErrors));
          }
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
    state.current = {
      draft: state.current.draft,
      saved: latest.body_markdown,
      revision: latest.body_revision,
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

  const disabled = !canEdit || !writable;
  const edit = (next: string) => {
    setDraft(next);
    setSaveState("idle");
    if (autosave.current) clearTimeout(autosave.current);
    autosave.current = setTimeout(() => void commit(next), 800);
  };
  return (
    <div className="border-t pt-4">
      <div className="flex h-5 items-center justify-end pr-1" aria-live="polite">
        {saveState !== "idle" && (
          <span className="text-muted-foreground/70 text-xs">
            {t(saveState === "saving" ? "bodySaving" : "bodySaved")}
          </span>
        )}
      </div>
      {draft === null ? (
        <p className="text-muted-foreground pl-12 text-sm">{t("bodyLoading")}</p>
      ) : (
        <>
          <RecordPageEditor
            tableId={tableId}
            id={`record-body-${recordId}`}
            label={t("body")}
            value={draft}
            onChange={edit}
            onCommitValue={(next) => {
              setDraft(next);
              void commit(next);
            }}
            onCommit={() => {
              if (autosave.current) clearTimeout(autosave.current);
              if (state.current.draft !== null) void commit(state.current.draft);
            }}
            disabled={disabled}
          />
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
