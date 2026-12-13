// The API's request and response shapes, as the app uses them. App code imports from "@/lib/types".
//
// `api-schema.ts` is GENERATED (`pnpm gen:api`, openapi-typescript) from the API's OpenAPI document. The
// contracts §9 additions are taken from it directly below; the older shapes stay hand-written here because
// the generated names differ (IssueOut, CorrectionOut, History...) and some generated fields are looser
// (`status: string`). The `Conforms` checks at the end make `tsc` fail when the generated schema and these
// types drift apart. Search responses have no schema in the API (they are a dict), so SearchHit is hand-written.
import type * as Gen from "./api-schema";

export interface FileSummary {
  id: string;
  original_name: string;
  kind: "pdf" | "image" | "xlsx" | "xls" | "csv" | null;
  size_bytes: number;
  status: "uploaded" | "processing" | "completed" | "completed_with_errors" | "failed" | "rejected";
  error_code: string | null;
  page_count: number | null;
  pages_done: number;
  current_stage: StageRun["stage"] | null;
  duplicate_of: string | null;
  created_at: string;
  updated_at: string;
  /** §9 (generated). Optional: an older server sends none. */
  invoice_counts?: Gen.InvoiceCounts;
  /** §9 */
  documents_failed?: number;
}

export interface StageRun {
  stage: "inspect" | "acquire" | "segment" | "extract" | "verify" | "ground" | "repair" | "score" | "persist" | "validate" | "index";
  status: "running" | "succeeded" | "failed";
  attempt: number;
  run_no: number;
  duration_ms: number | null;
  error_code: string | null;
  document_id: string | null;
  started_at: string;
}

export interface DocumentSummary {
  id: string;
  page_from: number;
  page_to: number;
  status: "pending" | "processing" | "completed" | "failed";
  error_code: string | null;
  invoice_id: string | null;
  uncertain_split: boolean;
}

export interface FileDetail extends FileSummary {
  stages: StageRun[];
  documents: DocumentSummary[];
  run_no: number;
}

export interface FileList {
  items: FileSummary[];
  total: number;
}

export interface ReprocessBody { only_failed?: boolean }
export interface SegmentsBody { segments: [number, number][] }
export interface LoginBody { email: string; password: string }
export interface Me { id: string; email: string; role: "viewer" | "reviewer" | "admin" }
export interface ApiErrorBody { code: string; detail?: string }

// §8 invoices and review. Money values are decimal strings ("1234.50"), never JSON numbers.
/** bbox is in pixels of the stored page PNG; spreadsheet evidence has `cell` and no page or box. */
export interface Evidence { line_id?: string; cell?: string; page_no: number | null; bbox: [number, number, number, number] | null }
export interface FieldMeta {
  confidence: number;
  source: "model" | "human" | "sheet";
  evidence: Evidence[];
  raw_text: string | null;
  signals: Record<string, number>;
  rejected: { value: string; reason: string } | null;
  notes: string[];
}
export interface Issue {
  id: string;
  code: string;
  severity: "error" | "warning" | "info";
  field: string | null;
  message: string;
  details: Record<string, unknown>;
  resolved_at: string | null;
}
export interface LineItem {
  position: number;
  description: string | null;
  quantity: string | null;
  unit_price: string | null;
  amount: string | null;
  meta: { evidence: Evidence[]; notes: string[]; confidence?: number };
}
export interface InvoiceSummary {
  id: string;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  total: string | null;
  currency: string | null;
  review_status: "auto_approved" | "needs_review" | "approved" | "rejected";
  needs_review: boolean;
  issue_counts: { error: number; warning: number; info: number };
  file_id: string;
  created_at: string;
  /** §9: for bulk approve with If-Match. */
  version?: number;
}
export interface InvoiceDetail extends InvoiceSummary {
  customer_name: string | null;
  subtotal: string | null;
  tax: string | null;
  line_items: LineItem[];
  field_meta: Partial<Record<"invoice_number" | "invoice_date" | "supplier_name" | "customer_name" | "subtotal" | "tax" | "total" | "currency", FieldMeta>>;
  issues: Issue[];
  document: { id: string; file_id: string; page_from: number; page_to: number; doc_type: string };
  /** The document's pages, numbered as in the file (the page-image route takes this number). */
  pages: { page_no: number; width: number; height: number }[];
  version: number;
  /** The server's REVIEW_THRESHOLD, so confidence bands match its low_confidence issues (ruling R45). */
  review_threshold: number;
}
export interface InvoiceList { items: InvoiceSummary[]; total: number }
export interface InvoicePatch {
  fields?: Partial<Record<keyof InvoiceDetail["field_meta"], string | null>>;
  line_items?: LineItem[];
  /** §9: field paths checked against the page and found right: kept, marked human, their doubt resolved. */
  confirm?: string[];
}
/** §9 (generated): optional body of approve and reject. */
export type DecisionBody = Gen.DecisionBody;
/** §9 (generated). `user_email` is null for a user who has since been deleted. */
export type Decision = Gen.DecisionOut;
export interface Correction { field_path: string; old_value: string | null; new_value: string | null; user_email: string; created_at: string }
export interface ExtractionRun {
  id: string;
  provider: string;
  model: string;
  prompt_version: string;
  created_at: string;
  usage: { input_tokens: number; output_tokens: number; cost_usd: string | null; latency_ms: number };
}
export interface InvoiceHistory { corrections: Correction[]; runs: ExtractionRun[]; /** §9 */ decisions?: Decision[] }

// §8 search, reconciliation and stats.
/** What smart mode read from a sentence. Dates are YYYY-MM-DD, totals decimal strings. */
export interface ParsedQuery {
  semantic_query: string | null;
  supplier: string | null;
  date_from: string | null;
  date_to: string | null;
  min_total: string | null;
  max_total: string | null;
  currency: string | null;
}
/**
 * `matched` is null when the list comes from filters alone (no words to rank by). Contracts §8 makes a hit a
 * full InvoiceSummary; servers before the UI milestone fix sent no issue_counts, file_id or created_at, so
 * those are optional here and every reader must cope without them.
 */
export interface SearchHit extends Omit<InvoiceSummary, "issue_counts" | "file_id" | "created_at"> {
  issue_counts?: InvoiceSummary["issue_counts"];
  file_id?: string;
  created_at?: string;
  matched: "exact_id" | "keyword" | "semantic" | "both" | "trigram" | null;
}
export interface SearchResponse {
  items: SearchHit[];
  /** The number of ranked candidates, not a count of matches. */
  total: number;
  parsed: ParsedQuery | null;
  /** Smart mode hit its per-user limit and ran as a normal hybrid search. */
  smart_limited?: boolean;
}
export interface ReconciliationCreate { left_file_id: string; right_file_id: string }
export interface ReconciliationItem {
  left_id: string | null;
  right_id: string | null;
  /** missing_right: only in the left file (right_id null); missing_left: only in the right file. */
  outcome: "match" | "mismatch" | "missing_left" | "missing_right";
  /** field → [left value, right value] */
  diffs: Record<string, [string | null, string | null]>;
  notes: string[];
}
export interface Reconciliation {
  id: string;
  left_file_id: string;
  right_file_id: string;
  created_at: string;
  summary: { match: number; mismatch: number; missing_left: number; missing_right: number };
  items: ReconciliationItem[];
}
export interface Stats {
  /** Shares from 0 to 1; both are 0 when there are no invoices yet. */
  straight_through_rate: number;
  review_rate: number;
  /** Keyed by field path with line indexes dropped, e.g. "line_items.amount". */
  corrections_by_field: Record<string, number>;
  stage_latency_ms: Record<string, { p50: number; p95: number }>;
  /** Decimal string in US dollars (six places); null when no run recorded a cost. */
  cost_usd_per_document: string | null;
  documents_by_status: Record<string, number>;
  /** §9 */
  invoices_total?: number;
  /** §9 (generated) */
  review_backlog?: Gen.Backlog;
  /** §9: failed documents by error code. */
  failures_by_code?: Record<string, number>;
  /** §9: decimal string in US dollars. */
  cost_usd_total?: string | null;
}

// --- drift checks: a generated shape must still fit the type the app uses ------------------------------
type Conforms<Generated extends Mine, Mine> = Generated;
export type _InvoiceSummary = Conforms<Gen.InvoiceSummary, InvoiceSummary>;
export type _InvoiceList = Conforms<Gen.InvoiceList, InvoiceList>;
export type _Stats = Conforms<Gen.Stats, Stats>;
export type _Decisions = Conforms<Gen.History["decisions"], NonNullable<InvoiceHistory["decisions"]>>;
export type _Confirm = Conforms<Gen.PatchBody["confirm"], NonNullable<InvoicePatch["confirm"]>>;
