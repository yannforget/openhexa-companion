import { type VariantProps, cva } from "class-variance-authority";
import type { ComponentProps, HTMLAttributes, ReactNode } from "react";
import { cn, focusOnMount } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center whitespace-nowrap rounded-full border px-2.5 py-0.5 text-xs font-medium",
  {
    variants: {
      variant: {
        default: "border-transparent bg-primary/10 text-primary-strong",
        secondary: "border-border bg-muted text-muted-foreground",
        destructive: "border-destructive/30 bg-destructive/10 text-destructive",
        warning: "border-amber-300 bg-amber-50 text-amber-800",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  },
);

export interface BadgeProps
  extends HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

export function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant, className }))} {...props} />;
}

export function Alert({
  className,
  variant = "destructive",
  ...props
}: ComponentProps<"div"> & { variant?: "destructive" | "info" }) {
  return (
    <div
      role="alert"
      className={cn(
        "rounded-md border px-4 py-3 text-sm",
        variant === "destructive"
          ? "border-destructive/30 bg-destructive/5 text-destructive"
          : "border-border bg-muted text-foreground",
        className,
      )}
      {...props}
    />
  );
}

/** Error of a submitted form. Takes focus when it appears, which also scrolls to it. */
export function FormError({ children }: { children: ReactNode }) {
  return (
    <Alert ref={focusOnMount} tabIndex={-1}>
      {children}
    </Alert>
  );
}
