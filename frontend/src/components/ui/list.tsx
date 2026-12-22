import type { HTMLAttributes, LiHTMLAttributes } from "react";
import { cn } from "@/lib/utils";

/** Bordered list, used for every set of similar rows. */
export function List({ className, ...props }: HTMLAttributes<HTMLUListElement>) {
  return (
    <ul
      className={cn("divide-y divide-border rounded-md border border-border text-sm", className)}
      {...props}
    />
  );
}

export function ListItem({ className, ...props }: LiHTMLAttributes<HTMLLIElement>) {
  return <li className={cn("px-4 py-3", className)} {...props} />;
}
