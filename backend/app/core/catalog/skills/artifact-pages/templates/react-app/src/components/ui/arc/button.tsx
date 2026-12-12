// Adapted from Arc UI (https://uiarc.dev), free MIT component "button"
// (registry: https://uiarc.dev/r/button.json). Changes: Motion and CSS
// modules replaced with Tailwind utilities and CSS transitions, so the
// artifact template needs no extra dependency; every animation is
// motion-safe, so prefers-reduced-motion turns it off. Copyright (c) 2026 Elia Kuratli. Licence: MIT,
// see licenses/components.toml and NOTICE in the platform repository.

import type { ButtonHTMLAttributes } from "react";
import { cn } from "../../../lib/utils";

export type ArcButtonVariant = "primary" | "secondary" | "ghost" | "danger";
export type ArcButtonSize = "sm" | "md" | "lg";

export interface ArcButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ArcButtonVariant;
  size?: ArcButtonSize;
  loading?: boolean;
}

const VARIANTS: Record<ArcButtonVariant, string> = {
  primary: "bg-primary text-primary-foreground border-primary hover:opacity-90",
  secondary: "bg-card text-foreground border-border hover:bg-muted",
  ghost: "bg-transparent text-muted-foreground border-transparent hover:bg-muted hover:text-foreground",
  danger: "bg-card text-red-700 border-border hover:border-red-300 hover:bg-red-50 dark:text-red-300 dark:hover:bg-red-950",
};
const SIZES: Record<ArcButtonSize, string> = {
  sm: "min-h-8 rounded-md px-3 text-sm",
  md: "min-h-9 rounded-lg px-4 text-sm",
  lg: "min-h-10 rounded-lg px-5 text-sm",
};

// Arc's press feedback without Motion: a small scale on active, suppressed
// for reduced motion and while loading. Loading keeps the button focusable
// and swallows presses instead of disabling it.
export function ArcButton({
  className, variant = "primary", size = "md", loading = false, disabled, children, onClick, type = "button", ...props
}: ArcButtonProps) {
  return (
    <button
      type={type}
      disabled={disabled}
      aria-busy={loading || undefined}
      aria-disabled={loading || undefined}
      onClick={loading ? (event) => event.preventDefault() : onClick}
      className={cn(
        "relative inline-flex touch-manipulation select-none items-center justify-center gap-2 whitespace-nowrap border font-medium transition motion-safe:active:scale-[0.97] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50 [&_svg]:size-4",
        VARIANTS[variant], SIZES[size], className,
      )}
      {...props}
    >
      {loading ? (
        <span aria-hidden="true" className="absolute size-4 rounded-full border-2 border-current border-r-transparent motion-safe:animate-spin" />
      ) : null}
      <span className={cn("inline-flex items-center gap-2", loading && "opacity-0")}>{children}</span>
    </button>
  );
}
