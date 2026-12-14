"use client";

import { useEffect, useState } from "react";
import { Globe } from "lucide-react";
import { useTranslations } from "next-intl";

import {
  Badge,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui";
import { listSharedNetworkTargets } from "@/lib/network-connections-api";
import type { NetworkTarget } from "@/types/network-connections";

export interface NetworkTargetPickerProps {
  label?: string;
  value: string | null;
  onChange: (targetId: string | null) => void;
  disabled?: boolean;
  error?: string;
}

/**
 * Which shared network target a step calls (#485). Only HTTP, HTTPS and MCP
 * targets the caller may use are offered; the step stores the id alone, and
 * the destination stays whatever an administrator pinned on that target.
 */
export function NetworkTargetPicker({
  value,
  onChange,
  disabled,
  error,
  label,
}: NetworkTargetPickerProps) {
  const t = useTranslations("workflows");
  const caption = label ?? t("pickerNetworkTargetLabel");
  const [targets, setTargets] = useState<NetworkTarget[] | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    listSharedNetworkTargets(controller.signal)
      .then((list) =>
        setTargets(
          list.items.filter(
            (target) => target.can_use && ["http", "https", "mcp"].includes(target.service_type),
          ),
        ),
      )
      .catch(() => {
        if (!controller.signal.aborted) setTargets([]);
      });
    return () => controller.abort();
  }, []);

  const orphaned =
    value !== null && targets !== null && !targets.some((target) => target.id === value);

  return (
    <div className="space-y-2">
      <Label>{caption}</Label>
      <Select
        value={value ?? undefined}
        onValueChange={(next) => onChange(next)}
        disabled={disabled}
      >
        <SelectTrigger aria-label={caption}>
          <SelectValue placeholder={t("pickerNetworkTargetPlaceholder")} />
        </SelectTrigger>
        <SelectContent>
          {(targets ?? []).map((target) => (
            <SelectItem key={target.id} value={target.id}>
              <span className="flex items-center gap-2">
                <Globe className="h-3.5 w-3.5 shrink-0" />
                <span className="truncate">{target.label}</span>
                <Badge variant="outline">{target.service_type.toUpperCase()}</Badge>
                <span className="text-muted-foreground truncate">{target.hostname}</span>
              </span>
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {targets !== null && targets.length === 0 && (
        <p className="text-muted-foreground text-xs">{t("pickerNetworkTargetsEmpty")}</p>
      )}
      {orphaned && <p className="text-foreground/70 text-xs">{t("pickerNetworkTargetOrphaned")}</p>}
      {error !== undefined && <p className="text-destructive text-xs">{error}</p>}
    </div>
  );
}
