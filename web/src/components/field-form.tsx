"use client";
import { CircleCheck, UserCheck } from "lucide-react";
import { useEffect, useState } from "react";
import { confidenceBand, REVIEW_THRESHOLD, type Band } from "@/lib/bbox";
import { rejectedReason } from "@/lib/errors";
import { INVOICE_NOTES, issueSentence, noteSentence, signalReasons } from "@/lib/issues";
import { DOC_TYPE_LABELS, FIELD_LABELS } from "@/lib/labels";
import { isDecimal } from "@/lib/money";
import type { FieldName, InvoiceDetail, InvoicePatch } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Button } from "./ui/button";
import { Input } from "./ui/input";

export const FIELD_ORDER = Object.keys(FIELD_LABELS) as FieldName[];
const MONEY = new Set<FieldName>(["subtotal", "tax", "total"]);
/** Issues a person can settle by checking the page and saying the value is right (contracts §9 confirm). */
export const CONFIRMABLE = new Set(["low_confidence", "ungrounded_value", "ambiguous_date"]);

/** Light format checks so an obviously wrong value is caught before the round trip. The server still decides. */
const FORMAT: Partial<Record<FieldName, [RegExp | ((s: string) => boolean), string]>> = {
  subtotal: [isDecimal, "Use digits and a dot, like 1234.50, with a minus sign for credits."],
  tax: [isDecimal, "Use digits and a dot, like 1234.50, with a minus sign for credits."],
  total: [isDecimal, "Use digits and a dot, like 1234.50, with a minus sign for credits."],
  invoice_date: [/^\d{4}-\d{2}-\d{2}$/, "Use year-month-day, like 2026-11-28."],
  currency: [/^[A-Z]{3}$/, "Use a three-letter currency code, like EUR."],
};

const SEVERITY = { error: 0, warning: 1, info: 2 } as const;
const BAND_TEXT: Record<Band, string> = { high: "High", medium: "Medium", low: "Low" };
const BAND_EDGE: Record<Band, string> = { high: "", medium: "border-l-[3px] border-l-caution", low: "border-l-[3px] border-l-alert" };
const BAND_DOT: Record<Band, string> = { high: "bg-ledger", medium: "bg-caution", low: "bg-alert" };

/** "GBP 2,867.68" is 2867.68 and "Northwind Finance Ltd " is the same name: only a reading that really differs is worth showing. */
const sameReading = (raw: string, value: string) => {
  const flat = (x: string) => x.replace(/^[A-Z]{3}\s+|\s+[A-Z]{3}$|[£€$,\s]/g, "").toLowerCase();
  return flat(raw) === flat(value);
};

/** An empty input means null; surrounding spaces are not part of a value. */
export const norm = (s: string): string | null => (s.trim() === "" ? null : s.trim());

export function formatProblem(name: FieldName, v: string | null): string | null {
  const rule = FORMAT[name];
  if (!rule || v === null) return null;
  const ok = typeof rule[0] === "function" ? rule[0](v) : rule[0].test(v);
  return ok ? null : rule[1];
}

interface Props {
  invoice: InvoiceDetail;
  onSave: (patch: InvoicePatch, version: number) => void;
  onFocusField: (name: FieldName) => void;
  /** Unsaved edits, reported after each change, so the screen can save them with the line items in one PATCH. */
  onPending?: (p: Pending | null) => void;
  readOnly?: boolean;
  /** A save is in flight: inputs are read-only so nothing typed now is lost when the new version lands. */
  saving?: boolean;
  /** Can a person say "correct as read" here (a reviewer, the invoice not locked)? */
  canConfirm?: boolean;
}

/** Unsaved edits of one section; `ok` is false while any of them would fail the format check. */
export interface Pending { patch: InvoicePatch; ok: boolean }

/** Pending edits travel through a string key so the effect runs only when they really change. */
export function fromKey(key: string): Pending | null {
  if (!key) return null;
  const [patch, ok] = JSON.parse(key) as [InvoicePatch, boolean];
  return { patch, ok };
}

/** The eight extracted fields. Enter saves every changed field, Escape reverts the one in focus, or leaves it when nothing changed. */
export function FieldForm({ invoice, onSave, onFocusField, onPending, readOnly: viewOnly, saving, canConfirm }: Props) {
  const readOnly = viewOnly || saving;
  const threshold = invoice.review_threshold ?? REVIEW_THRESHOLD; // older responses may lack it
  const [drafts, setDrafts] = useState<Partial<Record<FieldName, string>>>({});
  const [tried, setTried] = useState(false);
  // A new version (our save, or a reload after a conflict) replaces every draft; focus stays where it is.
  const [seen, setSeen] = useState(invoice.version);
  if (seen !== invoice.version) { setSeen(invoice.version); setDrafts({}); setTried(false); }

  const value = (n: FieldName) => drafts[n] ?? invoice[n] ?? "";
  const changed = FIELD_ORDER.filter((n) => drafts[n] !== undefined && norm(drafts[n]) !== invoice[n]);
  const fromSheet = invoice.pages.length === 0;

  const patch: InvoicePatch = { fields: Object.fromEntries(changed.map((n) => [n, norm(drafts[n]!)])) };
  const ok = !changed.some((n) => formatProblem(n, norm(drafts[n]!)));
  const pendingKey = changed.length ? JSON.stringify([patch, ok]) : "";
  useEffect(() => { onPending?.(fromKey(pendingKey)); }, [pendingKey, onPending]);

  function save(confirm?: FieldName) {
    if ((!changed.length && !confirm) || readOnly) return;
    const bad = changed.find((n) => formatProblem(n, norm(drafts[n]!)));
    if (bad) { setTried(true); document.getElementById(`field-${bad}`)?.focus(); return; }
    onSave(confirm ? { ...(changed.length ? patch : {}), confirm: [confirm] } : patch, invoice.version);
  }

  function revert(n: FieldName) {
    setDrafts(({ [n]: _gone, ...rest }) => rest);
  }

  return (
    <div className="flex flex-col">
      <div className="grid grid-cols-[7rem_minmax(0,1fr)_5.5rem] items-center gap-x-3 border-b border-rule py-1.5 text-meta xl:grid-cols-[7rem_minmax(0,1fr)_6.5rem]">
        <span className="font-medium text-ink-2">Document type</span>
        <span className="text-ink">{DOC_TYPE_LABELS[invoice.document.doc_type] ?? invoice.document.doc_type}</span>
      </div>
      {FIELD_ORDER.map((n) => {
        const id = `field-${n}`; // one form per page; the issue list focuses fields by this id
        const meta = invoice.field_meta[n];
        const isNull = invoice[n] === null;
        const human = meta?.source === "human";
        const band = meta && !isNull && !human ? confidenceBand(meta.confidence, threshold) : null;
        const dirty = changed.includes(n);
        const problem = tried && dirty ? formatProblem(n, norm(drafts[n]!)) : null;
        // worst first, so the line's "Error:" label and its sentence are about the same issue
        const issues = invoice.issues.filter((i) => i.field === n && !i.resolved_at).sort((a, b) => SEVERITY[a.severity] - SEVERITY[b.severity]);
        const why = isNull && !human
          ? meta?.rejected
            ? `Read as “${meta.rejected.value}”. ${rejectedReason(meta.rejected.reason)}`
            : fromSheet ? "Not found in the spreadsheet row." : rejectedReason(undefined)
          : null;
        // S1: say why a value is less than certain, and what the model actually read when it differs
        const reasons = band && band !== "high" ? signalReasons(meta!.signals) : [];
        const readAs = meta?.raw_text && !isNull && !human && !why && !sameReading(meta.raw_text, invoice[n]!) ? meta.raw_text : null;
        const notes = (meta?.notes ?? []).filter((x) => !INVOICE_NOTES.has(x)).map(noteSentence);
        const confirmable = canConfirm && !isNull && !human && !dirty && issues.some((i) => CONFIRMABLE.has(i.code));
        const described = [`${id}-band`, why && `${id}-why`, (reasons.length || readAs) && `${id}-reasons`, issues.length && `${id}-issues`, notes.length && `${id}-notes`, problem && `${id}-hint`].filter(Boolean).join(" ");

        return (
          <div key={n} className={cn("grid grid-cols-[7rem_minmax(0,1fr)_5.5rem] gap-x-3 gap-y-1 py-1.5 xl:grid-cols-[7rem_minmax(0,1fr)_6.5rem]", n === "total" ? "border-t-[3px] border-double border-t-rule-strong" : "border-b border-rule")}>
            <label htmlFor={id} className="pt-1.5 text-meta font-medium text-ink-2">{FIELD_LABELS[n]}</label>
            <Input
              id={id}
              value={value(n)}
              readOnly={readOnly}
              inputMode={MONEY.has(n) ? "decimal" : undefined}
              autoComplete="off"
              spellCheck={false}
              aria-describedby={described}
              aria-invalid={problem ? true : undefined}
              aria-keyshortcuts={confirmable ? "Alt+Y" : undefined}
              onFocus={() => onFocusField(n)}
              onChange={(e) => setDrafts((d) => ({ ...d, [n]: e.target.value }))}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.ctrlKey && !e.metaKey && !e.nativeEvent.isComposing) { e.preventDefault(); save(); }
                if (e.key === "Escape") {
                  e.preventDefault();
                  // the first Escape undoes the draft; the next leaves the field so single-key shortcuts work again
                  if (drafts[n] !== undefined) revert(n); else e.currentTarget.blur();
                }
                if (e.altKey && e.code === "KeyY" && confirmable) { e.preventDefault(); save(n); }
              }}
              className={cn(
                "h-8 text-meta",
                MONEY.has(n) && "text-right",
                n === "total" && "font-medium",
                band ? BAND_EDGE[band] : isNull && !human ? "border-l-[3px] border-l-alert" : "",
                dirty && "border-l-[3px] border-l-ink bg-paper",
                readOnly && "bg-paper",
              )}
            />
            <span id={`${id}-band`} className="flex items-center gap-1.5 pt-1.5 text-xs text-ink-2">
              {dirty ? (
                <span className="font-medium text-ink">Unsaved</span>
              ) : human ? (
                <><UserCheck aria-hidden size={14} strokeWidth={1.5} className="text-ledger" />{isNull ? "Cleared" : "Corrected"}{" "}<span className="sr-only">by a person</span></>
              ) : band ? (
                <>
                  <span aria-hidden className={cn("size-2 shrink-0 rounded-[2px]", BAND_DOT[band])} />
                  <span className={band === "high" ? "text-ink-3" : "font-medium"}>{BAND_TEXT[band]}</span>{" "}<span className="sr-only">confidence</span>
                  {band !== "high" && <span className="text-ink-3">{Math.round(meta!.confidence * 100)}%</span>}
                </>
              ) : (
                <><span aria-hidden className="size-2 rounded-[2px] border border-alert" />No value</>
              )}
            </span>
            {(why || reasons.length > 0 || readAs || issues.length > 0 || notes.length > 0 || problem || confirmable) && (
              <div className="col-start-2 col-end-4 flex flex-col gap-0.5 text-xs">
                {problem && <p id={`${id}-hint`} className="text-alert">{problem}</p>}
                {why && (
                  <p id={`${id}-why`} className="text-ink-2">
                    {why}
                    {meta?.rejected && !readOnly && !dirty && (
                      // C2: accepting a set-aside value is one click; it is still saved (and recorded) by the person
                      <button type="button" onClick={() => { setDrafts((d) => ({ ...d, [n]: meta.rejected!.value })); document.getElementById(id)?.focus(); }}
                        className="ml-1.5 rounded px-1 text-ledger underline underline-offset-2 hover:text-ledger-deep focus-visible:outline-2 focus-visible:outline-ledger">
                        Use {meta.rejected.value}
                      </button>
                    )}
                  </p>
                )}
                {(reasons.length > 0 || readAs) && (
                  <p id={`${id}-reasons`} className="text-ink-3">
                    {[readAs && `Read as “${readAs}”`, ...reasons].filter(Boolean).join(". ")}.
                  </p>
                )}
                {issues.length > 0 && (
                  // C1: one line; the full list is in Issues above
                  <p id={`${id}-issues`} className={issues.some((i) => i.severity === "error") ? "text-alert" : issues.some((i) => i.severity === "warning") ? "text-caution" : "text-ink-2"}>
                    <span className="font-medium">{issues.some((i) => i.severity === "error") ? "Error" : issues.some((i) => i.severity === "warning") ? "Warning" : "Note"}:</span>{" "}
                    {issueSentence(issues[0]!, invoice)}{issues.length > 1 && ` And ${issues.length - 1} more in Issues.`}
                  </p>
                )}
                {notes.length > 0 && <p id={`${id}-notes`} className="text-ink-3">{notes.join(" ")}</p>}
                {confirmable && (
                  <div>
                    <Button size="sm" variant="ghost" disabled={saving} onClick={() => save(n)} className="-ml-2 text-ledger hover:text-ledger-deep"
                      title="The value matches the page: keep it and mark it checked (Alt+Y in the field)">
                      <CircleCheck aria-hidden strokeWidth={1.5} />Correct as read
                    </Button>
                  </div>
                )}
              </div>
            )}
          </div>
        );
      })}
      {!viewOnly && changed.length > 0 && (
        <div className="flex flex-wrap items-center gap-3 pt-3 text-meta text-ink-2">
          <span className="flex-1">{changed.length === 1 ? "1 unsaved change" : `${changed.length} unsaved changes`}. Enter saves, Escape undoes the field you are in.</span>
          <Button size="sm" variant="ghost" disabled={saving} onClick={() => setDrafts({})}>Discard</Button>
          <Button size="sm" variant="primary" disabled={saving} onClick={() => save()}>{saving ? "Saving" : "Save changes"}</Button>
        </div>
      )}
    </div>
  );
}
