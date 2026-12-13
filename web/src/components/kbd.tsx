import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

/** A keycap for shortcut hints, styled like the ones on the Files screen. */
export function Kbd({ className, ...props }: ComponentProps<"kbd">) {
  return <kbd className={cn("rounded border border-rule-strong bg-sheet px-1 font-sans text-key text-ink-2", className)} {...props} />;
}
