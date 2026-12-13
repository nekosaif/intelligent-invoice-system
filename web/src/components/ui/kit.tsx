import type React from "react";
// Small shared pieces, so the same thing looks and behaves the same on every screen.
import { CircleCheck, CircleX, TriangleAlert } from "lucide-react";
import Link from "next/link";
import type { ComponentProps, ReactNode } from "react";
import { cn } from "@/lib/utils";
import { Button } from "./button";
import { fieldClass } from "./input";

/** A native select with the text field's look and height. */
export function Select({ className, ...props }: ComponentProps<"select">) {
  return <select className={cn(fieldClass, "pr-8", className)} {...props} />;
}

/**
 * Pressed buttons on a shaded track. The pressed one steps up to the sheet with a hairline, like the
 * sidebar's current page: quieter than a solid fill, and the primary action keeps the colour.
 */
export function ToggleGroup<T extends string | undefined>({ label, value, options, onChange, className }: {
  label: string; value: T; options: { value: T; label: ReactNode; title?: string }[]; onChange: (v: T) => void; className?: string;
}) {
  return (
    <div role="group" aria-label={label} className={cn("inline-flex flex-wrap rounded-md bg-shade p-0.5", className)}>
      {options.map((o) => (
        <button key={String(o.value ?? "all")} type="button" aria-pressed={value === o.value} title={o.title} onClick={() => onChange(o.value)}
          className={cn("h-7 rounded-[5px] px-2.5 text-meta transition-colors focus-visible:outline-2 focus-visible:outline-ledger",
            value === o.value ? "bg-sheet font-medium text-ink shadow-[inset_0_0_0_1px_var(--color-rule-strong)]" : "text-ink-2 hover:text-ink")}>
          {o.label}
        </button>
      ))}
    </div>
  );
}

const TONES = {
  alert: [CircleX, "border-alert/30 bg-alert-soft text-alert"],
  caution: [TriangleAlert, "border-caution/30 bg-caution-soft text-caution"],
  done: [CircleCheck, "border-rule bg-sheet text-ink"],
} as const;

/** A one-line message in the flow of the page: alert for failures, caution for things to know, done for news. */
export function Notice({ tone, children, action, role, className }: {
  tone: keyof typeof TONES; children: ReactNode; action?: ReactNode; role?: "alert" | "status"; className?: string;
}) {
  const [Icon, toneClass] = TONES[tone];
  return (
    <div role={role ?? (tone === "alert" ? "alert" : undefined)}
      className={cn("flex items-start gap-2 rounded-md border px-3 py-2 text-meta", toneClass, className)}>
      <Icon aria-hidden size={16} strokeWidth={1.5} className={cn("mt-0.5 shrink-0", tone === "done" && "text-ledger")} />
      <div className="min-w-0 flex-1">{children}</div>
      {action && <div className="-my-0.5 shrink-0">{action}</div>}
    </div>
  );
}

/** A load that failed: what happened, and Retry. */
export function LoadFailed({ message, onRetry, retrying }: { message: string; onRetry: () => void; retrying?: boolean }) {
  return (
    <Notice tone="alert" action={<Button size="sm" onClick={onRetry} disabled={retrying}>{retrying ? "Retrying" : "Retry"}</Button>}>
      {message}
    </Notice>
  );
}

/** Nothing here, said plainly, with the way back or forward. Not an alarm: a 404 is neutral ink. */
export function EmptyState({ title, children, href, action }: { title: string; children?: ReactNode; href?: string; action?: string }) {
  return (
    <div className="flex flex-col items-start gap-2 py-10">
      <title>{`${title} – Docintel`}</title>
      <h1 className="text-xl font-medium">{title}</h1>
      {children && <p className="max-w-xl text-ink-2">{children}</p>}
      {href && action && <Link href={href} className="mt-1 text-ledger underline underline-offset-2 hover:text-ledger-deep">{action}</Link>}
    </div>
  );
}

/** A table that is loading: its frame, header and shaded bars, so nothing jumps when the rows arrive. Static, no pulse. */
export function SkeletonRows({ label, cols, rows = 6, pageTitle }: { label: string; cols: number; rows?: number; pageTitle?: string }) {
  return (
    <div role="status" className="overflow-hidden rounded-lg border border-rule bg-sheet">
      {pageTitle && <title>{`${pageTitle} – Docintel`}</title>}
      <span className="sr-only">{label}</span>
      <table aria-hidden className="ledger w-full border-collapse">
        <thead><tr>{Array.from({ length: cols }, (_, c) => <th key={c} className="h-9 px-3"><span className="block h-2.5 w-16 rounded-sm bg-shade" /></th>)}</tr></thead>
        <tbody>
          {Array.from({ length: rows }, (_, r) => (
            <tr key={r}>{Array.from({ length: cols }, (_, c) => <td key={c} className="h-11 px-3"><span className={cn("block h-3 rounded-sm bg-shade", c === 0 ? "w-40" : "w-20")} /></td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Native <dialog> ignores clicks on its backdrop; close when the click lands outside the dialog's own box. */
export const closeOnBackdrop = (onClose: () => void) => (e: React.MouseEvent<HTMLDialogElement>) => {
  if (e.target !== e.currentTarget) return; // a click inside the content; the box test below covers its blank areas
  const r = e.currentTarget.getBoundingClientRect();
  if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) onClose();
};
