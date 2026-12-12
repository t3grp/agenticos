// Adapted from Arc UI (https://uiarc.dev), free MIT component "skeleton"
// (registry: https://uiarc.dev/r/skeleton.json). Changes: Motion and CSS
// modules replaced with Tailwind utilities and CSS transitions, so the
// artifact template needs no extra dependency; every animation is
// motion-safe, so prefers-reduced-motion turns it off. Copyright (c) 2026 Elia Kuratli. Licence: MIT,
// see licenses/components.toml and NOTICE in the platform repository.

import type { CSSProperties, ReactNode } from "react";
import { cn } from "../../../lib/utils";

export interface ArcSkeletonProps {
  label?: string;
  lines?: number;
  avatar?: boolean;
  className?: string;
  children?: ReactNode;
  loading?: boolean;
}

// A calm staggered pulse that rests: finite iterations, and none at all
// under prefers-reduced-motion (motion-safe only).
export function ArcSkeleton({ label = "Loading content", lines = 3, avatar = false, className, children, loading = true }: ArcSkeletonProps) {
  if (children !== undefined && !loading) return <>{children}</>;
  const count = Math.min(Math.max(Math.floor(lines), 1), 6);
  return (
    <div role="status" aria-label={label} aria-busy="true" className={cn("flex w-full items-start gap-4", className)}>
      {avatar ? <span aria-hidden="true" className="size-9 flex-none rounded-full bg-muted motion-safe:animate-pulse" /> : null}
      <span aria-hidden="true" className="grid flex-1 gap-3 pt-1">
        {Array.from({ length: count }, (_, index) => (
          <span
            key={index}
            style={{ animationDelay: `${index * 90}ms` } as CSSProperties}
            className={cn(
              "block h-3 rounded-md bg-muted motion-safe:animate-pulse",
              index === 0 && "h-4 w-1/2",
              index === count - 1 && count > 1 && "w-3/4",
            )}
          />
        ))}
      </span>
    </div>
  );
}
