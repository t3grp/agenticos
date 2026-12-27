"use client";

import {
  Check,
  CircleAlert,
  CircleX,
  LoaderCircle,
  MessageSquare,
  type LucideIcon,
} from "lucide-react";
import { useTranslations } from "next-intl";

import { Badge, type BadgeProps } from "@/components/ui/badge";
import type { OverviewItem, OverviewStatus } from "@/lib/overview-api";

const LOOK: Record<OverviewStatus, { icon: LucideIcon; variant: BadgeProps["variant"] }> = {
  needs_you: { icon: CircleAlert, variant: "warning" },
  stopped: { icon: CircleX, variant: "destructive" },
  working: { icon: LoaderCircle, variant: "secondary" },
  open: { icon: MessageSquare, variant: "outline" },
  done: { icon: Check, variant: "success" },
};

/** Where one chat stands, in words beside its colour. */
export function OverviewStatusBadge({ item }: { item: OverviewItem }) {
  const t = useTranslations("overview.status");
  const { icon: Icon, variant } = LOOK[item.status];
  return (
    <Badge variant={variant} className="shrink-0">
      <Icon className="size-3.5" aria-hidden />
      {t(item.status)}
    </Badge>
  );
}
