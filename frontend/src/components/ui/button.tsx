"use client";

import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-full text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-[var(--fg-primary)] disabled:pointer-events-none disabled:opacity-45 min-h-[44px] px-4 select-none active:scale-[0.99]",
  {
    variants: {
      variant: {
        default:
          "bg-[var(--fg-primary)] text-[var(--bg-canvas)] hover:opacity-90",
        outline:
          "border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-primary)] hover:border-[var(--border-strong)] hover:bg-[var(--bg-elevated)]",
        subtle:
          "bg-[var(--bg-subtle)] text-[var(--fg-primary)] hover:bg-[var(--border-hairline)]",
        ghost:
          "bg-transparent text-[var(--fg-secondary)] hover:bg-[var(--bg-subtle)] hover:text-[var(--fg-primary)]",
        safe:
          "border border-[var(--accent-safe)]/30 bg-[var(--accent-safe-soft)] text-[var(--accent-safe)] hover:border-[var(--accent-safe)]/60",
      },
      size: {
        default: "min-h-[44px] px-4 py-2 text-sm",
        sm: "min-h-[44px] px-3.5 py-1.5 text-xs",
        lg: "min-h-[48px] px-6 py-3 text-sm",
        icon: "min-h-[44px] min-w-[44px] p-0",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  }
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  asChild?: boolean;
}

const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, asChild = false, ...props }, ref) => {
    const Comp = asChild ? Slot : "button";
    return (
      <Comp
        className={cn(buttonVariants({ variant, size, className }))}
        ref={ref}
        {...props}
      />
    );
  }
);
Button.displayName = "Button";

export { Button, buttonVariants };
