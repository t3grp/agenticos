import { cva, type VariantProps } from "class-variance-authority";
import type { HTMLAttributes } from "react";
import { cn } from "../../lib/utils";

// shadcn badge pattern. Status with a tone and a dot: use arc/badge.
const badgeVariants = cva(
  "inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-xs font-medium tabular-nums",
  { variants: { variant: {
      default: "bg-primary text-primary-foreground",
      secondary: "bg-muted text-foreground",
      outline: "border border-border text-foreground",
    } }, defaultVariants: { variant: "secondary" } },
);
export interface BadgeProps extends HTMLAttributes<HTMLSpanElement>, VariantProps<typeof badgeVariants> {}
export function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant }), className)} {...props} />;
}
