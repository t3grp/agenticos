import type { HTMLAttributes } from "react";
import { cn } from "../../lib/utils";

// shadcn alert pattern, for empty, error and unavailable states.
export function Alert({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div role="alert" className={cn("rounded-lg border border-border bg-card p-4 text-sm", className)} {...props} />;
}
export function AlertTitle({ className, ...props }: HTMLAttributes<HTMLHeadingElement>) {
  return <h4 className={cn("font-semibold tracking-tight", className)} {...props} />;
}
export function AlertDescription({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("text-muted-foreground", className)} {...props} />;
}
