// Development-only data for the MSW mock API (NEXT_PUBLIC_MOCK_API=1). Never imported by production code paths.
import type { DocumentSummary, FileDetail, FileKind, FileStatus, StageName, StageRun } from "@/lib/types";

const T0 = Date.now();
const ago = (min: number) => new Date(T0 - min * 60_000).toISOString();
let n = 0;
export const uid = (p: string) => `${p}-${(++n).toString(16).padStart(4, "0")}-7c1e-4a2b-9d3f-${(T0 + n).toString(16).slice(-12)}`;

/** A finished run of a stage: started `startMin` minutes ago, took `ms`. */
export const run = (stage: StageName, startMin: number, ms: number, extra: Partial<StageRun> = {}): StageRun => ({
  stage, status: "succeeded", attempt: 1, run_no: 1, duration_ms: ms, error_code: null, document_id: null, started_at: ago(startMin), ...extra,
});

export const doc = (from: number, to: number, status: DocumentSummary["status"] = "completed", extra: Partial<DocumentSummary> = {}): DocumentSummary => ({
  id: uid("d"), page_from: from, page_to: to, status, error_code: null, invoice_id: status === "completed" ? uid("i") : null, uncertain_split: false, ...extra,
});

function file(name: string, kind: FileKind | null, size: number, status: FileStatus, createdMin: number, extra: Partial<FileDetail> = {}): FileDetail {
  return {
    id: uid("f"), original_name: name, kind, size_bytes: size, status, error_code: null,
    page_count: null, pages_done: 0, current_stage: null, duplicate_of: null,
    created_at: ago(createdMin), updated_at: ago(Math.max(0, createdMin - 1)),
    stages: [], documents: [], run_no: 1, ...extra,
  };
}

/** Document-level runs for one finished document. */
function docRuns(d: DocumentSummary, start: number, fail?: string): StageRun[] {
  const base = { document_id: d.id };
  if (fail) {
    return [
      run("extract", start, 41_200, { ...base, status: "failed", error_code: fail }),
      run("extract", start - 0.2, 38_900, { ...base, status: "failed", error_code: fail, attempt: 2 }),
    ];
  }
  return [
    run("extract", start, 14_300, base), run("verify", start - 0.3, 6_100, base), run("ground", start - 0.4, 90, base),
    run("score", start - 0.4, 40, base), run("persist", start - 0.4, 120, base), run("validate", start - 0.45, 310, base),
    run("index", start - 0.5, 870, base),
  ];
}

export function seed(): FileDetail[] {
  // Fixed ids where a document has an invoice in ./invoices.ts, so "Review invoice" opens it.
  const nwDocs = [
    doc(1, 2, "completed", { id: "d-nw-1", invoice_id: "inv-nw-1" }), doc(3, 3, "failed", { id: "d-nw-3", error_code: "llm_refused", invoice_id: "inv-nw-3" }),
    doc(4, 6, "completed", { id: "d-nw-4", invoice_id: "inv-nw-4" }), doc(7, 9, "completed", { id: "d-nw-7", invoice_id: "inv-nw-7", uncertain_split: true }),
  ];
  const invDocs = [doc(1, 1, "completed", { id: "d-halden", invoice_id: "inv-halden" })];
  const cnDocs = [doc(1, 1, "completed", { id: "d-halden-cn", invoice_id: "inv-credit" })];
  const original = file("INV-88213 Halden Freight.pdf", "pdf", 412_000, "completed", 300, {
    id: "f-halden", page_count: 1, pages_done: 1, documents: invDocs,
    stages: [run("inspect", 300, 380), run("acquire", 299.9, 1_240), run("segment", 299.8, 210), ...docRuns(invDocs[0]!, 299.7)],
  });

  return [
    file("acme-supplies-2026-q4-statement-run.pdf", "pdf", 186_400_000, "processing", 6, {
      page_count: 1000, pages_done: 412, current_stage: "acquire",
      stages: [run("inspect", 6, 4_900), run("acquire", 5.9, null as unknown as number, { status: "running", duration_ms: null })],
    }),
    file("scan_0042.jpg", "image", 3_850_000, "uploaded", 0.2),
    file("lumen-energy-october.pdf", "pdf", 1_920_000, "processing", 3, {
      page_count: 6, pages_done: 6, current_stage: "extract",
      documents: [doc(1, 3, "processing"), doc(4, 6, "pending")],
      stages: [run("inspect", 3, 420), run("acquire", 2.9, 7_800), run("segment", 2.7, 2_300, { attempt: 1 })],
    }),
    file("Q3 statements (locked).pdf", "pdf", 2_210_000, "rejected", 42, {
      error_code: "encrypted", stages: [run("inspect", 42, 610, { status: "failed", error_code: "encrypted" })],
    }),
    file("Halden Freight credit note CN-2291.pdf", "pdf", 96_000, "completed", 20, {
      id: "f-halden-cn", page_count: 1, pages_done: 1, documents: cnDocs,
      stages: [run("inspect", 20, 210), run("acquire", 19.9, 640), run("segment", 19.8, 90), ...docRuns(cnDocs[0]!, 19.7)],
    }),
    file("northwind-invoices-nov.pdf", "pdf", 6_730_000, "completed_with_errors", 95, {
      id: "f-northwind", page_count: 9, pages_done: 9, documents: nwDocs,
      stages: [
        run("inspect", 95, 520), run("acquire", 94.9, 21_400), run("segment", 94.5, 3_900),
        ...nwDocs.flatMap((d, i) => docRuns(d, 94.4 - i * 0.6, d.status === "failed" ? "llm_refused" : undefined)),
      ],
    }),
    file("vendor-payments-export.xlsx", "xlsx", 88_000, "rejected", 120, {
      error_code: "macro_enabled", stages: [run("inspect", 120, 300, { status: "failed", error_code: "macro_enabled" })],
    }),
    file("fax-receipts-dec.tiff", "image", 14_200_000, "failed", 160, {
      page_count: 4, pages_done: 0, error_code: "ocr_unavailable",
      stages: [
        run("inspect", 160, 700),
        run("acquire", 159.9, 180_000, { status: "failed", error_code: "ocr_unavailable" }),
        run("acquire", 156.8, 180_000, { status: "failed", error_code: "ocr_unavailable", attempt: 2 }),
        run("acquire", 153.7, 180_000, { status: "failed", error_code: "ocr_unavailable", attempt: 3 }),
      ],
    }),
    file("supplier-register-2026.xlsx", "xlsx", 1_340_000, "completed", 210, {
      id: "f-register", stages: [run("inspect", 210, 950), run("acquire", 209.9, 3_100), run("extract", 209.8, 9_800), run("validate", 209.6, 2_200), run("index", 209.5, 6_400)],
    }),
    file("supplier-register-2025.xlsx", "xlsx", 2_610_000, "completed", 2_900, {
      id: "f-register-2025", stages: [run("inspect", 2_900, 1_020), run("acquire", 2_899.9, 4_400), run("extract", 2_899.8, 21_300), run("validate", 2_899.4, 3_900), run("index", 2_899.3, 12_100)],
    }),
    file("INV-88213 Halden Freight (1).pdf", "pdf", 412_000, "completed", 30, {
      page_count: 1, pages_done: 1, duplicate_of: original.id, documents: [], stages: [run("inspect", 30, 90)],
    }),
    original,
  ];
}
