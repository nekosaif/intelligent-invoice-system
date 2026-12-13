"use client";
import { TriangleAlert } from "lucide-react";
import type React from "react";
import { Fragment, useEffect, useState } from "react";
import { diffAmounts, fmtMoney, isDecimal, lineCheck, sumAmounts } from "@/lib/money";
import type { InvoiceDetail, InvoicePatch, LineItem } from "@/lib/types";
import { cn } from "@/lib/utils";
import { fromKey, norm, type Pending } from "./field-form";
import { Button } from "./ui/button";

type Col = "description" | "quantity" | "unit_price" | "amount";
const COLS: { col: Col; label: string; head: string; numeric: boolean }[] = [
  { col: "description", label: "description", head: "Description", numeric: false },
  { col: "quantity", label: "quantity", head: "Qty", numeric: true },
  { col: "unit_price", label: "unit price", head: "Unit price", numeric: true },
  { col: "amount", label: "amount", head: "Amount", numeric: true },
];

interface Props {
  invoice: InvoiceDetail;
  onSave: (patch: InvoicePatch, version: number) => void;
  onFocusRow: (index: number) => void;
  onPending?: (p: Pending | null) => void;
  readOnly?: boolean;
  /** A save is in flight: cells are read-only until the new version lands. */
  saving?: boolean;
}

/** Editable line items. Each row checks quantity × unit price against the amount as you type, in exact decimals. */
export function LineItems({ invoice, onSave, onFocusRow, onPending, readOnly: viewOnly, saving }: Props) {
  const readOnly = viewOnly || saving;
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [tried, setTried] = useState(false);
  const [seen, setSeen] = useState(invoice.version);
  if (seen !== invoice.version) { setSeen(invoice.version); setDrafts({}); setTried(false); }

  const items = invoice.line_items;
  const value = (i: number, c: Col) => drafts[`${i}.${c}`] ?? items[i]![c] ?? "";
  // Only edited cells change; untouched values go back exactly as they came.
  const merged: LineItem[] = items.map((li, i) => ({ ...li, ...Object.fromEntries(COLS.map(({ col }) => { const d = drafts[`${i}.${col}`]; return [col, d === undefined ? li[col] : norm(d)]; })) }));
  const dirty = merged.some((li, i) => COLS.some(({ col }) => li[col] !== items[i]![col]));
  const badCell = (i: number, c: Col) => c !== "description" && merged[i]![c] !== null && !isDecimal(merged[i]![c]!);

  const ok = !merged.some((_, i) => COLS.some(({ col }) => badCell(i, col)));
  const pendingKey = dirty ? JSON.stringify([{ line_items: merged }, ok]) : "";
  useEffect(() => { onPending?.(fromKey(pendingKey)); }, [pendingKey, onPending]);

  function save() {
    if (!dirty || readOnly) return;
    if (!ok) { setTried(true); return; }
    onSave({ line_items: merged }, invoice.version);
  }

  if (!items.length) return <p className="py-3 text-meta text-ink-3">No line items were read from this document.</p>;
  const sum = sumAmounts(merged.map((li) => li.amount));
  // Shown as raw decimals like the cells above: the cells must stay raw because the format check rejects commas.
  const gap = sum !== null && invoice.subtotal !== null && lineCheck("1", sum, invoice.subtotal) ? diffAmounts(sum, invoice.subtotal) : null;

  return (
    <div className="overflow-x-auto rounded-lg border border-rule bg-sheet">
      <table className="ledger w-full border-collapse text-left text-meta">
        <thead className="text-ink-3">
          <tr>
            <th scope="col" className="h-8 w-9 pl-3 pr-1 text-right font-medium">No.</th>
            {COLS.map(({ col, head, numeric }) => (
              <th key={col} scope="col" className={cn("px-1 font-medium", numeric && "text-right", col === "quantity" ? "w-14" : numeric ? "w-24" : "", col === "amount" && "pr-3")}>{head}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {merged.map((li, i) => {
            const check = lineCheck(li.quantity, li.unit_price, li.amount);
            const checkId = `line-${i}-check`;
            return (
              <Fragment key={li.position}>
              <tr onFocus={() => onFocusRow(i)} className="align-top">
                <td className="py-1.5 pl-3 pr-1 pt-3 text-right text-ink-3">{li.position}</td>
                {COLS.map(({ col, label, numeric }) => {
                  const k = `${i}.${col}`;
                  const changed = li[col] !== items[i]![col];
                  return (
                    <td key={col} className={cn("px-1 py-1.5", col === "amount" && "pr-3")}>
                      <CellInput
                        multiline={col === "description"}
                        id={`line-${i}-${col}`}
                        aria-label={`Line ${li.position} ${label}`}
                        title={col === "description" ? (value(i, col) || undefined) : undefined}
                        aria-describedby={check && (col === "amount" || col === "quantity" || col === "unit_price") ? checkId : undefined}
                        aria-invalid={tried && badCell(i, col) ? true : undefined}
                        value={value(i, col)}
                        readOnly={readOnly}
                        inputMode={numeric ? "decimal" : undefined}
                        autoComplete="off"
                        spellCheck={false}
                        onChange={(e) => setDrafts((d) => ({ ...d, [k]: e.target.value }))}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" && !e.ctrlKey && !e.metaKey && !e.nativeEvent.isComposing) { e.preventDefault(); save(); }
                          if (e.key === "Escape") {
                            e.preventDefault();
                            if (drafts[k] !== undefined) setDrafts(({ [k]: _gone, ...rest }) => rest); else e.currentTarget.blur();
                          }
                        }}
                        className={cn(
                          "w-full rounded-[4px] border border-transparent bg-transparent px-1.5 text-ink transition-colors hover:border-rule-strong focus-visible:border-ledger focus-visible:bg-sheet focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-ledger/30 aria-invalid:border-alert",
                          col === "description" ? "field-sizing-content min-h-7 resize-none py-1 leading-5" : "h-7",
                          numeric && "text-right",
                          changed && "border-rule-strong bg-paper",
                          check && col === "amount" && "text-caution",
                        )}
                      />
                    </td>
                  );
                })}
              </tr>
              {check && (
                <tr className="[&>td]:border-t-0!">
                  <td />
                  <td colSpan={4} className="px-2.5 pb-2 pr-3">
                    <p id={checkId} className="flex items-start gap-1.5 text-xs text-caution">
                      <TriangleAlert aria-hidden size={14} strokeWidth={1.5} className="mt-px shrink-0" />
                      <span><span className="font-medium">Warning:</span> {li.quantity} × {fmtMoney(li.unit_price)} is {fmtMoney(check.expected)}, but the amount is {fmtMoney(li.amount)}.</span>
                    </p>
                  </td>
                </tr>
              )}
              </Fragment>
            );
          })}
        </tbody>
        <tfoot className="text-ink-2">
          <tr className="border-t-[3px] border-double border-rule-strong">
            <td colSpan={4} className="py-2 pl-3 text-right">Lines add up to</td>
            <td className="py-2 pl-1 pr-[1.125rem] text-right font-medium text-ink">{sum ?? ""}</td>
          </tr>
          <tr className={cn(gap && "text-caution")}>
            <td colSpan={4} className="pb-2 pl-3 text-right">
              {gap && <TriangleAlert aria-hidden size={14} strokeWidth={1.5} className="mr-1 inline align-[-2px]" />}
              Subtotal on the invoice{gap && <span>, differs by {gap}</span>}
            </td>
            <td className={cn("pb-2 pl-1 pr-[1.125rem] text-right", gap ? "font-medium" : "text-ink")}>{invoice.subtotal ?? "None"}</td>
          </tr>
        </tfoot>
      </table>
      {!viewOnly && dirty && (
        <div className="flex items-center gap-3 border-t border-rule px-3 py-2 text-meta text-ink-2">
          <span className="flex-1">
            {tried ? <span className="text-alert">Quantities and prices must be plain numbers, like 12 or 1234.50. </span> : null}
            Line changes are not saved yet. Enter saves them, Escape undoes the cell you are in.
          </span>
          <Button size="sm" variant="ghost" disabled={saving} onClick={() => { setDrafts({}); setTried(false); }}>Discard</Button>
          <Button size="sm" variant="primary" disabled={saving} onClick={save}>{saving ? "Saving" : "Save lines"}</Button>
        </div>
      )}
    </div>
  );
}

/** One cell editor. The description wraps to show all of its text (field-sizing; older browsers scroll one row). */
function CellInput({ multiline, ...props }: { multiline: boolean } & React.InputHTMLAttributes<HTMLInputElement> & React.TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return multiline ? <textarea rows={1} {...(props as React.TextareaHTMLAttributes<HTMLTextAreaElement>)} /> : <input {...(props as React.InputHTMLAttributes<HTMLInputElement>)} />;
}
