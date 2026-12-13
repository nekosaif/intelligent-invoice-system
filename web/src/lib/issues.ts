// The server's issue messages and field notes are developer strings ("supplier_name confidence 0.58 is below
// 0.85", "ambiguous_date"). The person reading them gets a sentence written here from the code, the field
// and the details (contracts §9); a code this table does not know falls back to the server's own words.
import { rejectedReason } from "./errors";
import { FIELD_LABELS, fieldPathLabel } from "./labels";
import { fmtMoney, sumAmounts } from "./money";
import type { FieldName, InvoiceDetail, Issue } from "./types";

/** "line_items[4].amount" → { position: 4, column: "amount" }. Older servers sent field "line_items" with a 0-based details.position. */
export function issueLine(i: Pick<Issue, "field" | "details">): { position: number; column: string | null } | null {
  const m = /^line_items\[(\d+)\](?:\.(\w+))?$/.exec(i.field ?? "");
  if (m) return { position: Number(m[1]), column: m[2] ?? null };
  if (i.field === "line_items" && typeof i.details.position === "number") return { position: i.details.position + 1, column: null };
  return null;
}

const str = (v: unknown) => (typeof v === "string" || typeof v === "number" ? String(v) : null);
const money = (v: unknown) => { const s = str(v); return s === null ? null : fmtMoney(s); };
const pct = (v: unknown) => (typeof v === "number" ? `${Math.round(v * 100)}%` : null);
const sentence = (s: string) => { const t = s.trim(); return t ? t[0]!.toUpperCase() + t.slice(1) + (/[.?]$/.test(t) ? "" : ".") : t; };
const label = (field: string | null) => (field ? fieldPathLabel(field) : "This value");
const lower = (field: string | null) => label(field).toLowerCase();

/** One plain sentence for an issue, with the numbers in it when the server sent them. */
export function issueSentence(i: Issue, inv?: InvoiceDetail): string {
  const d = i.details;
  const meta = i.field && inv ? inv.field_meta[i.field as FieldName] : undefined;
  switch (i.code) {
    case "missing_field":
      return `${label(i.field)} was not found. Enter it from the page.`;
    case "line_amount_mismatch": {
      const at = issueLine(i);
      const li = at && inv?.line_items.find((l) => l.position === at.position);
      const exp = money(d.expected), act = money(d.actual ?? li?.amount);
      const lead = at ? `Line ${at.position}: ` : "";
      if (exp && act) return `${lead}${li?.quantity && li.unit_price ? `${li.quantity} × ${fmtMoney(li.unit_price)}` : "quantity × unit price"} is ${exp}, but the amount reads ${act}.`;
      return `${lead}quantity × unit price does not match the amount.`;
    }
    case "lines_sum_mismatch": {
      const sum = inv ? sumAmounts(inv.line_items.map((l) => l.amount)) : null;
      return sum && inv?.subtotal ? `The lines add up to ${fmtMoney(sum)}, but the subtotal reads ${fmtMoney(inv.subtotal)}.` : "The line amounts do not add up to the subtotal.";
    }
    case "lines_tax_inclusive":
      return "The line amounts include tax, so they add up to the total rather than the subtotal.";
    case "totals_mismatch": {
      const exp = money(d.expected) ?? (inv?.subtotal && inv.tax ? fmtMoney(sumAmounts([inv.subtotal, inv.tax])) : null);
      const act = money(d.actual) ?? (inv?.total ? fmtMoney(inv.total) : null);
      return exp && act ? `Subtotal plus tax is ${exp}, but the total reads ${act}.` : "Subtotal plus tax does not equal the total.";
    }
    case "negative_amount":
      return "The total is negative, but the document is not a credit note.";
    case "invalid_currency":
      return `${inv?.currency ? `“${inv.currency}”` : "The currency"} is not a currency code. Use a three-letter code like GBP.`;
    case "date_in_future":
      return "The invoice date is in the future.";
    case "date_too_old":
      return "The invoice date is more than 10 years ago.";
    case "low_confidence": {
      const c = pct(d.confidence ?? meta?.confidence), t = pct(d.threshold ?? inv?.review_threshold);
      return `${label(i.field)} is uncertain${c ? ` (confidence ${c}${t ? `, review below ${t}` : ""})` : ""}. Check it against the page.`;
    }
    case "ungrounded_value":
      return meta?.rejected
        ? `The model read the ${lower(i.field)} as “${meta.rejected.value}”. ${rejectedReason(meta.rejected.reason)}`
        : `The model's ${lower(i.field)} was set aside because it is not in the text it pointed to.`;
    case "ambiguous_date":
      return `${meta?.raw_text ? `“${meta.raw_text}”` : "The date"} could be read day first or month first. Check it against the page.`;
    case "duplicate_invoice":
      return "Another invoice has the same supplier and invoice number.";
    case "possible_duplicate":
      return "Another invoice has a near-identical number with the same supplier, total and date.";
    case "uncertain_split":
      return "Where this document starts or ends is uncertain. A page may belong to the document next to it.";
    case "low_quality_scan":
      return "The scan is poor, so the reader was unsure of some words. Check the values against the page.";
    case "suspicious_content":
      return "The page contains text that reads like instructions to the model. Check every value against the page.";
    default:
      return sentence(i.message || i.code.replaceAll("_", " "));
  }
}

/** Notes the whole invoice carries, shown once above the fields rather than under each one. */
export const INVOICE_NOTES = new Set(["extraction_refused", "extraction_failed"]);

/** One sentence for a field note code (field_meta.notes). Free-text notes are tidied, never dropped. */
export function noteSentence(note: string): string {
  switch (note) {
    case "ambiguous_date": return "The date could be read day first or month first.";
    case "two_digit_year": return "The year was written with two digits.";
    case "inherited_invoice_number": return "The invoice number was carried over from the row above.";
    case "extraction_refused": return "The model declined to read this document, so every value is empty. Enter them from the page.";
    case "extraction_failed": return "Reading this document failed, so every value is empty. Enter them from the page, or reprocess the file.";
  }
  const unparseable = /^unparseable_(\w+)$/.exec(note);
  if (unparseable) return `The spreadsheet cell could not be read as ${(FIELD_LABELS[unparseable[1] as FieldName] ?? unparseable[1]!.replaceAll("_", " ")).toLowerCase()}.`;
  const ungrounded = /^(.+?):ungrounded:(\w+)$/.exec(note);
  if (ungrounded) return `${ungrounded[1]}: ${rejectedReason(ungrounded[2])}`;
  if (/context overflow/.test(note)) return `${sentence(note.split(":")[0]!).slice(0, -1)} was too long for the model in one go, so it was read in parts.`;
  return sentence(note.replaceAll("_", " "));
}

/**
 * Why a field's confidence is what it is, from the scorer's features (services/core pipeline/confidence.py
 * `features()`): grounded_exact, grounded_fuzzy, inferred, ocr_conf, agree, disagree, arith_ok, arith_fail,
 * source_text_layer, source_sheet, ambiguous. Each is 0 or 1 except ocr_conf. Empty when nothing is worth saying.
 */
export function signalReasons(s: Record<string, number>): string[] {
  const out: string[] = [];
  const on = (k: string) => s[k] === 1;
  const grounded = on("grounded_exact") || on("grounded_fuzzy");
  if (on("grounded_exact")) out.push("Exact match to the page text");
  else if (on("grounded_fuzzy")) out.push("Close but not exact match to the page text");
  else if (on("inferred")) out.push("Worked out, not printed on the page");
  else if ("grounded_exact" in s || "grounded_fuzzy" in s) out.push("Not found in the page text");
  if (on("disagree")) out.push("Second read disagreed");
  // reader confidence means something only for a value found in OCR text; ungrounded fields carry ocr_conf 0
  const ocr = s.ocr_conf;
  if (grounded && !on("source_text_layer") && !on("source_sheet") && ocr !== undefined && ocr < 0.9) out.push(`Reader confidence ${ocr.toFixed(2)}`);
  if (on("arith_fail")) out.push("The amounts do not add up");
  if (on("ambiguous")) out.push("Date order is ambiguous");
  return out;
}

/** Short names for issue codes, for filters and counts. */
export const ISSUE_LABELS: Record<string, string> = {
  missing_field: "Missing value",
  line_amount_mismatch: "Line amount does not match",
  lines_sum_mismatch: "Lines do not add up",
  totals_mismatch: "Totals do not add up",
  low_confidence: "Uncertain value",
  ungrounded_value: "Value set aside",
  ambiguous_date: "Ambiguous date",
  duplicate_invoice: "Duplicate",
  possible_duplicate: "Possible duplicate",
  uncertain_split: "Uncertain split",
  low_quality_scan: "Poor scan",
  invalid_currency: "Invalid currency",
  negative_amount: "Negative total",
  date_in_future: "Date in the future",
  date_too_old: "Very old date",
  suspicious_content: "Suspicious content",
};

export const issueCounts = (c: { error: number; warning: number; info: number }) =>
  [c.error && `${c.error} ${c.error === 1 ? "error" : "errors"}`, c.warning && `${c.warning} ${c.warning === 1 ? "warning" : "warnings"}`].filter(Boolean).join(", ") || "No errors or warnings";
