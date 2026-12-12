// Adapted from Arc UI (https://uiarc.dev), free MIT component "badge"
// (registry: https://uiarc.dev/r/badge.json). Changes: Motion and CSS
// modules replaced with Tailwind utilities and CSS transitions, so the
// artifact template needs no extra dependency; every animation is
// motion-safe, so prefers-reduced-motion turns it off. Copyright (c) 2026 Elia Kuratli. Licence: MIT,
// see licenses/components.toml and NOTICE in the platform repository.

import type { HTMLAttributes, ReactNode } from "react";
import { cn } from "../../../lib/utils";

export type ArcBadgeTone = "neutral" | "success" | "info" | "warning" | "danger";

export interface ArcBadgeProps extends HTMLAttributes<HTMLSpanElement> {
  tone?: ArcBadgeTone;
  icon?: ReactNode;
  dot?: boolean;
  outline?: boolean;
  pill?: boolean;
}

// One tint formula per tone, in utilities: tinted surface, deepened text in
// light mode, pastel text in dark, dot in the pure tone.
const TONES: Record<ArcBadgeTone, string> = {
  neutral: "bg-muted text-foreground [&_.arc-dot]:bg-muted-foreground",
  success: "bg-emerald-500/10 text-emerald-800 dark:text-emerald-200 [&_.arc-dot]:bg-emerald-500",
  info: "bg-sky-500/10 text-sky-800 dark:text-sky-200 [&_.arc-dot]:bg-sky-500",
  warning: "bg-amber-500/10 text-amber-900 dark:text-amber-200 [&_.arc-dot]:bg-amber-500",
  danger: "bg-red-500/10 text-red-800 dark:text-red-200 [&_.arc-dot]:bg-red-500",
};

export function ArcBadge({ tone = "neutral", icon, dot = false, outline = false, pill = false, className, children, ...props }: ArcBadgeProps) {
  return (
    <span
      className={cn(
        "inline-flex min-h-6 flex-none items-center justify-center gap-1.5 border border-transparent px-2.5 text-xs font-medium tabular-nums transition-colors motion-reduce:transition-none [&_svg]:size-3.5",
        pill ? "rounded-full" : "rounded-md",
        outline && "border-current/20",
        TONES[tone], className,
      )}
      {...props}
    >
      {icon ? <span aria-hidden="true" className="inline-flex">{icon}</span>
        : dot ? <span aria-hidden="true" className="arc-dot size-1.5 rounded-full" /> : null}
      {children}
    </span>
  );
}
