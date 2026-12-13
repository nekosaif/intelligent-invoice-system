import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

/** One look for text fields and selects, so controls side by side share a height (36px). */
export const fieldClass =
  "h-9 w-full rounded-md border border-rule-strong bg-sheet px-3 text-sm text-ink placeholder:text-ink-3 focus-visible:border-ledger focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-ledger/30 aria-invalid:border-alert disabled:opacity-50";

export function Input({ className, ...props }: ComponentProps<"input">) {
  return (
    <input
      className={cn(fieldClass, className)}
      {...props}
    />
  );
}
