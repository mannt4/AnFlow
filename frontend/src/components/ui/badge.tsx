import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 font-mono text-[10px] font-medium uppercase tracking-[0.12em] whitespace-nowrap",
  {
    variants: {
      variant: {
        default:
          "border-[var(--border-hairline)] bg-[var(--bg-subtle)] text-[var(--fg-secondary)]",
        outline:
          "border-[var(--border-hairline)] bg-transparent text-[var(--fg-secondary)]",
        solid:
          "border-transparent bg-[var(--fg-primary)] text-[var(--bg-canvas)]",
        safe:
          "border-[var(--accent-safe)]/25 bg-[var(--accent-safe-soft)] text-[var(--accent-safe)]",
        warn:
          "border-[var(--accent-warn)]/30 bg-[var(--accent-warn-soft)] text-[var(--accent-warn)]",
        signal:
          "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-primary)]",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  }
);

export interface BadgeProps
  extends React.HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

export function Badge({ className, variant, ...props }: BadgeProps) {
  return (
    <span className={cn(badgeVariants({ variant }), className)} {...props} />
  );
}
