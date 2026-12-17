"use client";

import { useTranslations } from "next-intl";
import { useId } from "react";

import { FormField, Input, Textarea } from "@/components/ui";

/**
 * The optional deterministic check gate (#552): a shell command run in the
 * agent's sandbox workspace before each scheduled fire. Exit 0 fires,
 * non-zero skips that occurrence, a timeout or error skips it too and
 * counts toward auto-stop. No vault secrets are injected.
 */
export function CheckField({
  command,
  onCommandChange,
  timeoutSeconds,
  onTimeoutChange,
}: {
  command: string;
  onCommandChange: (value: string) => void;
  timeoutSeconds: string;
  onTimeoutChange: (value: string) => void;
}) {
  const t = useTranslations("triggers");
  const commandId = useId();
  const timeoutId = useId();
  return (
    <div className="space-y-3">
      <FormField label={t("check.label")} htmlFor={commandId} description={t("check.hint")}>
        <Textarea
          id={commandId}
          value={command}
          onChange={(event) => onCommandChange(event.target.value)}
          placeholder={t("check.placeholder")}
          rows={2}
          maxLength={4000}
          className="font-mono text-xs"
        />
      </FormField>
      {command.trim().length > 0 && (
        <FormField label={t("check.timeoutLabel")} htmlFor={timeoutId}>
          <Input
            id={timeoutId}
            type="number"
            min={1}
            max={300}
            value={timeoutSeconds}
            onChange={(event) => onTimeoutChange(event.target.value)}
          />
        </FormField>
      )}
    </div>
  );
}

/** The timeout as the API takes it, or null when the field is not a valid one. */
export function parseCheckTimeout(value: string): number | null {
  const parsed = Number(value);
  return Number.isInteger(parsed) && parsed >= 1 && parsed <= 300 ? parsed : null;
}
