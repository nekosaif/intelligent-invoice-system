import type { DocumentSummary, FieldName, FileStatus, ReviewStatus, StageName } from "./types";

/** Names finance staff see. The first six are fixed by the brief; the rest have no brief wording. */
export const STAGE_LABELS: Record<StageName, string> = {
  inspect: "Checking file",
  acquire: "Reading pages",
  segment: "Finding documents",
  extract: "Extracting",
  verify: "Second read",
  ground: "Matching evidence",
  repair: "Re-asking",
  score: "Scoring",
  persist: "Saving",
  validate: "Checking",
  index: "Indexing",
};

export const stageLabel = (s: string) => STAGE_LABELS[s as StageName] ?? s;

export const FILE_STATUS_LABELS: Record<FileStatus, string> = {
  uploaded: "Queued",
  processing: "Processing",
  completed: "Completed",
  completed_with_errors: "Completed with errors",
  failed: "Failed",
  rejected: "Rejected",
};

export const DOC_STATUS_LABELS: Record<DocumentSummary["status"], string> = {
  pending: "Waiting",
  processing: "Processing",
  completed: "Done",
  failed: "Failed",
};

export const isInFlight = (s: FileStatus) => s === "uploaded" || s === "processing";

/** Form order: who and what first, then the amounts, total last under the double rule. */
export const FIELD_LABELS: Record<FieldName, string> = {
  invoice_number: "Invoice number",
  invoice_date: "Invoice date",
  supplier_name: "Supplier",
  customer_name: "Customer",
  currency: "Currency",
  subtotal: "Subtotal",
  tax: "Tax",
  total: "Total",
};

export const REVIEW_STATUS_LABELS: Record<ReviewStatus, string> = {
  auto_approved: "Auto-approved",
  needs_review: "Needs review",
  approved: "Approved",
  rejected: "Rejected",
};

export const DOC_TYPE_LABELS: Record<string, string> = { invoice: "Invoice", receipt: "Receipt", credit_note: "Credit note", other: "Other document" };

/** "total" → "Total", "line_items[4].amount" → "Line 4 amount" (4 is the line's stored position, contracts §9),
 *  "line_items.amount" (stats, no position) → "Line item amount". */
export function fieldPathLabel(path: string): string {
  const line = /^line_items(?:\[(\d+)\])?(?:\.(\w+))?$/.exec(path);
  if (line) {
    const col = { description: "description", quantity: "quantity", unit_price: "unit price", amount: "amount" }[line[2] ?? ""] ?? line[2] ?? "";
    return `${line[1] === undefined ? "Line item" : `Line ${Number(line[1])}`}${col ? ` ${col}` : ""}`;
  }
  return FIELD_LABELS[path as FieldName] ?? path;
}
