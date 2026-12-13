import { CircleX, Info, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { issueLine, issueSentence } from "@/lib/issues";
import { fieldPathLabel } from "@/lib/labels";
import { invoicePath } from "@/lib/queries";
import { guardClick } from "@/lib/unsaved";
import type { InvoiceDetail, Issue } from "@/lib/types";
import { Stamp } from "./stamp";

const ORDER = { error: 0, warning: 1, info: 2 } as const;
const MARK = {
  error: { tone: "alert", icon: CircleX, word: "Error" },
  warning: { tone: "caution", icon: TriangleAlert, word: "Warning" },
  info: { tone: "quiet", icon: Info, word: "Note" },
} as const;

const plural = (n: number, one: string) => `${n} ${one}${n === 1 ? "" : "s"}`;
const action = "shrink-0 rounded px-1 pt-px text-ledger underline underline-offset-2 hover:text-ledger-deep focus-visible:outline-2 focus-visible:outline-ledger";

/** The other invoice a duplicate issue points at (contracts §9 details). */
export const duplicateOf = (i: Issue): string | null => {
  const id = i.details.original_invoice_id ?? i.details.other_invoice_id;
  return typeof id === "string" ? id : null;
};

/** Where a "Go to" jumps: a field name, or a line by its stored position. */
export function issueTarget(i: Issue): string | null {
  const line = issueLine(i);
  if (line) return `line_items[${line.position}]${line.column ? `.${line.column}` : ""}`;
  return i.field;
}

interface Props {
  issues: Issue[];
  invoice?: InvoiceDetail;
  onSelect: (field: string) => void;
  /** Duplicate issues: put the two records side by side. */
  onCompare?: (otherId: string) => void;
  /** Uncertain split: where the page ranges can be checked. */
  splitHref?: string;
}

/** Open validation issues, errors first, each written as a sentence. One tied to a field or line jumps to it. */
export function IssueList({ issues, invoice, onSelect, onCompare, splitHref }: Props) {
  const open = issues.filter((i) => !i.resolved_at).sort((a, b) => ORDER[a.severity] - ORDER[b.severity]);
  const resolved = issues.length - open.length;
  const errors = open.filter((i) => i.severity === "error").length;
  const warnings = open.filter((i) => i.severity === "warning").length;
  const notes = open.length - errors - warnings;
  const summary = [errors && plural(errors, "error"), warnings && plural(warnings, "warning"), notes && plural(notes, "note"), resolved && `${resolved} resolved`].filter(Boolean).join(", ");

  return (
    <section aria-labelledby="issues-h" className="flex flex-col gap-2">
      <div className="flex items-baseline gap-2">
        <h2 id="issues-h" className="text-section font-medium">Issues</h2>
        {summary && <span className="text-meta text-ink-3">{summary}</span>}
      </div>
      {open.length === 0 ? (
        <p className="text-meta text-ink-2">No open issues. Every check passed.</p>
      ) : (
        <ul className="rounded-lg border border-rule bg-sheet">
          {open.map((i) => {
            const m = MARK[i.severity];
            const target = issueTarget(i);
            const other = duplicateOf(i);
            return (
              <li key={i.id} className="flex flex-wrap items-start gap-x-3 gap-y-1 px-3 py-2 text-meta [&+li]:border-t [&+li]:border-rule">
                <span className="w-[5.5rem] shrink-0"><Stamp tone={m.tone} icon={m.icon}>{m.word}</Stamp></span>
                <span className="min-w-0 flex-1 basis-48 pt-px text-ink">{issueSentence(i, invoice)}</span>
                <span className="flex shrink-0 gap-2">
                  {other && <Link href={invoicePath(other)} onClick={guardClick} className={action}>Open the earlier invoice</Link>}
                  {other && onCompare && <button type="button" onClick={() => onCompare(other)} className={action}>Compare</button>}
                  {i.code === "uncertain_split" && splitHref && <Link href={splitHref} onClick={guardClick} className={action}>Check the split</Link>}
                  {target && !other && (
                    <button type="button" onClick={() => onSelect(target)} className={action}>Go to {fieldPathLabel(target).toLowerCase()}</button>
                  )}
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
