"use client";

import { useState } from "react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import { Button, Input } from "@/components/ui";
import { Label } from "@/components/ui/label";
import { useOrganizations } from "@/hooks";
import { getErrorMessage } from "@/lib/api-error";
import type { Organization } from "@/types";

/**
 * This organization's caps on table record files. Each cap only narrows a
 * file column: the effective limit is the smallest of the column's, this
 * organization's, and the platform's. An empty field removes that cap.
 * How long files live is the `table_files` retention class above.
 */
export function TableFileLimitsForm({ org }: { org: Organization }) {
  const t = useTranslations("pages.retention");
  const tErrors = useTranslations("errors");
  const { setTableFileLimits } = useOrganizations();
  const [maxMb, setMaxMb] = useState(
    org.table_file_max_bytes ? String(Math.round(org.table_file_max_bytes / (1024 * 1024))) : "",
  );
  const [maxPerCell, setMaxPerCell] = useState(
    org.table_file_max_per_cell ? String(org.table_file_max_per_cell) : "",
  );
  const [types, setTypes] = useState((org.table_file_allowed_extensions ?? []).join(", "));
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  const save = async () => {
    const extensions = types
      .split(/[\s,]+/)
      .map((item) => item.trim().toLowerCase().replace(/^\./, ""))
      .filter(Boolean);
    setSaving(true);
    setSaved(false);
    try {
      await setTableFileLimits(org.id, {
        table_file_max_bytes: maxMb ? Number(maxMb) * 1024 * 1024 : null,
        table_file_max_per_cell: maxPerCell ? Number(maxPerCell) : null,
        table_file_allowed_extensions: extensions.length ? [...new Set(extensions)] : null,
      });
      setSaved(true);
    } catch (error) {
      toast.error(getErrorMessage(error, tErrors));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-4 p-4">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <div className="space-y-1">
          <Label htmlFor="table-file-max-mb">{t("tableFileMaxMb")}</Label>
          <Input
            id="table-file-max-mb"
            type="number"
            min={1}
            max={50}
            value={maxMb}
            placeholder="50"
            onChange={(event) => setMaxMb(event.target.value)}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="table-file-max-per-cell">{t("tableFileMaxPerCell")}</Label>
          <Input
            id="table-file-max-per-cell"
            type="number"
            min={1}
            max={100}
            value={maxPerCell}
            onChange={(event) => setMaxPerCell(event.target.value)}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="table-file-types">{t("tableFileTypes")}</Label>
          {/* i18n-exempt: file extension examples, the same in every language */}
          <Input
            id="table-file-types"
            value={types}
            placeholder="pdf, png"
            onChange={(event) => setTypes(event.target.value)}
          />
        </div>
      </div>
      <div className="flex items-center gap-3">
        <Button type="button" disabled={saving} onClick={() => void save()}>
          {saving ? t("saving") : t("save")}
        </Button>
        {saved ? (
          <span role="status" className="text-muted-foreground text-[13px]">
            {t("saved")}
          </span>
        ) : null}
      </div>
    </div>
  );
}
