# Cross-lane contracts

Binding for every task. Where this file and the plan disagree, this file wins; where it and the spec disagree, the spec wins and this file gets fixed. Maintained by the build controller; tasks do not edit it.

## 1. Files API (Tasks 9, 18, 21 implement; Task 22 consumes)

```ts
type FileStatus = "uploaded" | "processing" | "completed" | "completed_with_errors" | "failed" | "rejected";
type FileKind = "pdf" | "image" | "xlsx" | "xls" | "csv";
type StageName = "inspect" | "acquire" | "segment" | "extract" | "verify" | "ground" | "repair" | "score" | "persist" | "validate" | "index";

interface FileSummary {
  id: string; original_name: string; kind: FileKind | null; size_bytes: number;
  status: FileStatus; error_code: string | null;
  page_count: number | null; pages_done: number;
  current_stage: StageName | null;        // latest running stage, null when not processing
  duplicate_of: string | null;
  created_at: string; updated_at: string; // ISO 8601 UTC
}
interface StageRun { stage: StageName; status: "running" | "succeeded" | "failed"; attempt: number; run_no: number;
  duration_ms: number | null; error_code: string | null; document_id: string | null; started_at: string }
interface DocumentSummary { id: string; page_from: number; page_to: number;
  status: "pending" | "processing" | "completed" | "failed"; error_code: string | null;
  invoice_id: string | null; uncertain_split: boolean }
interface FileDetail extends FileSummary { stages: StageRun[]; documents: DocumentSummary[]; run_no: number }
```

- `GET /api/v1/auth/me` → `{ id: string, email: string, role: "viewer" | "reviewer" | "admin" }`; `POST /api/v1/auth/login` body `{email, password}` → 200 same shape + session cookie; 401 `{code:"invalid_credentials"}`; 429 `{code:"rate_limited"}`.
- `GET /api/v1/files/{id}` returns only the current run's stages by default (`stages` filtered to `run_no == file.run_no`); `?all_runs=true` returns every run.
- `POST /api/v1/files` → 202 `FileSummary[]` (one per uploaded part, in order; `duplicate_of` set when the same SHA-256 exists). Multipart field `files`, at most 50 parts.
- `GET /api/v1/files?status=&limit=&offset=` → `{ items: FileSummary[], total: number }`, newest first, `limit` ≤ 100.
- `GET /api/v1/files/{id}` → `FileDetail`.
- `POST /api/v1/files/{id}/reprocess` body `{ only_failed?: boolean }` → 202 `FileDetail`. 409 `{code:"busy"}` while the file is processing.
- `PUT /api/v1/files/{id}/segments` body `{ segments: [number, number][] }` → 202 `FileDetail`; 422 when coverage of `1..page_count` is not full, ordered and non-overlapping; 409 while processing.
- `DELETE /api/v1/files/{id}` → 204 (admin); 409 while processing.
- Errors everywhere: `{ code: string, detail?: string }` with HTTP status; codes are the parser reject reasons plus pipeline codes (§3). `llm_timeout`: an LLM call took too long; transient (retried, reprocessable), distinct from `llm_unavailable` (unreachable or server error). Cloud mode only, both permanent: `llm_no_credentials` (no API key configured) and `llm_auth` (the API answered 401 or 403: the key is wrong, revoked or not entitled). Neither maps to `llm_bad_request`, which is for a request the API refused as malformed or too long.

## 2. Concurrency rules (Tasks 2, 9, 17, 18, 21)

- `files.sha256` has a UNIQUE index among rows with `deleted_at IS NULL`; a concurrent second upload of the same bytes resolves to `duplicate_of` via INSERT … ON CONFLICT, not a check-then-insert.
- Duplicate invoices (ruling R37): persist takes `lock_duplicate_key(session, supplier_norm, number_norm)` (= `pg_advisory_xact_lock(hashtext(supplier_norm || '|' || number_norm))`) BEFORE inserting or updating the invoice, then runs `find_duplicates` in the SAME transaction, then commits. The "original" is decided by `id` (uuidv7 generated at insert time, after the lock), never by `created_at DEFAULT now()` (transaction start time). Two simultaneous copies therefore serialize and the later one is flagged. Duplicates are looked for only within one source class (ruling R57): spreadsheet rows (file kind xlsx/xls/csv) against spreadsheet rows, PDF/image documents against documents; a register row matching a PDF invoice is the cross-verification case (reconciliation), not a duplicate.
- `field_meta[field]` shape (ruling R37): `{confidence, source: "model"|"human"|"sheet", evidence: [{line_id|cell, page_no, bbox}], raw_text, signals: {feature: value}, rejected: {value, reason} | null, notes: [str]}`. `notes` carries grounding notes such as `ambiguous_date`, `two_digit_year`, `inherited_invoice_number`.
- A file being processed rejects reprocess, segment edits and delete with 409. Every workflow writes results only if its `run_no` equals the file's current `run_no` (stale runs stop writing).
- `PATCH /invoices/{id}` is compare-and-swap: `UPDATE … WHERE id = :id AND version = :v`; zero rows → 409. `persist_extraction` locks the invoice row (`SELECT … FOR UPDATE`) and never overwrites `source: human` fields.

## 3. Service contract deltas from fix rounds (Tasks 5–8 → consumers in Task 9)

Parser (`services/parser`):
- Extra reject/status codes: 503 `{reason:"busy"}` (cache or tmpfs full; retry with backoff), 422 `{reason:"bad_range"}`.
- Page requests: `start`/`end` 1-based inclusive, at most 8 pages per request, DPI 72–400. Spans are one per PDF text object (not per visual line); `group_lines` builds lines.
- Sheets: `/rows` start 0-based, end exclusive, ≤ 5000 rows per request; CSV cells are strings or `None` (empty cell and ragged padding both `None`; no number parsing in the parser); a workbook over 2 M cells is rejected at `POST /blobs` (`too_large`).
- Deadlines: inspection `PARSE_TIMEOUT_S` 120 s, pages and sheets `PAGE_TIMEOUT_S` / `SHEET_TIMEOUT_S` 60 s; client timeouts must exceed these.
- Cache eviction is normal: `GET /blobs/{sha}` 404 → caller re-posts. Callers serialize re-posts per hash and back off on 503 (§4).
- Error semantics (after the trust-boundary review, Task 5b): callers key on HTTP status, not body. **422** = permanent, the file itself is bad (`{reason}` from the reject list). **404** = blob not in cache (also when it vanished mid-request) → re-post and retry. **503** = transient (`{reason: "busy" | "timeout"}`: cache/scratch full, spawn failure, child killed by a limit, deadline hit) → retry with backoff; after 5 attempts the page fails with error_code `parser_overloaded` (transient, reprocessable). All error bodies are `{reason}`.
- `POST /blobs` also returns `sheets_meta: [{index, name, n_rows, n_cols}]` for workbooks, so the core need not call `GET /sheet` (which remains for compatibility).
- Workbook numeric cells that are integral are returned as JSON integers (1001, not 1001.0); others as floats. CSV cells stay strings or null.
- Child outcome mapping (ruling R30): 422 `corrupt` for SIGSEGV, SIGBUS, SIGILL, SIGFPE, SIGABRT, SIGTRAP and any uncaught BaseException in the child (incl. Rust panics); 422 `too_large` (or `bad_range` for rows) when the child hits its OWN memory or file-size rlimit (a property of the file); 503 `busy` for ENOSPC, spawn failure, semaphore wait, or a SIGKILL the parent did not send; 503 `timeout` for the parent's deadline. The core reports exhausted retries as `parser_overloaded` (busy) or `parser_timeout` (timeout), both transient and reprocessable.
- Rows per call: `min(5000, 500000 // n_cols)`, computed from `sheets_meta`; larger requests get 422 `bad_range`.
- PDFs that open without a password but carry permission-only encryption are ACCEPTED with flag `permissions_encrypted` (ruling R31, spec deviation logged for the owner); PDFs that need a user password stay rejected `encrypted`.
- Pages on which `needs_ocr` is true still carry the visible text-layer spans; the core discards them and uses the OCR result.
- `end` omitted: pages → only `start`; rows → `start + 5000`. Callers always send `end`.

OCR (`services/ocr`):
- Ruling R15: when `engine == "paddleocr_vl"` every span `conf` is a synthetic 0.9 and carries no information. Task 15 treats `ocr_conf` as neutral for such pages (feature value equal to the calibration mean, or a separate `ocr_conf_known` flag).
- Ruling R14: when `png_b64` is present, it replaces the stored page image and all boxes refer to it (and `width`/`height` are its size).
- One engine lock per OCR process; a request may take up to 4 full reads (rotation retry). Client timeout ≥ 4 × single-read p95 + margin; Task 9 sets OCR_TIMEOUT_S = 180.
- OCR admits at most 4 concurrent requests (503 `{reason:"busy"}` beyond); the core sends at most 4 OCR calls in flight in total and pages within one batch sequentially. Input cap 16 MP. If the GPU engine fails at runtime, the service falls back to RapidOCR for that request and reports `engine: "rapidocr"` in the response.
- OCR throughput is roughly 28 pages/minute on CPU at best: the core's `ocr` queue must be fair across files (round-robin by file), so one 2000-page scan cannot starve everyone else.

## 4. Load and capacity rules (Task 9 onward)

- Parser cache is 1 GB (CACHE_MB 1024, TMPFS_MB 1536 within a 2 GB tmpfs): at most 2 files over 100 MB from the inspect POST through the last page batch at once (DBOS queue `large_files`, concurrency 2); page batches of one file run sequentially when its blob is evicted.
- GPU: before Task 18 completes, run both vLLM servers under the real queue concurrency (LLM 8, OCR 4) for 5 minutes and record peak memory; size `gpu_memory_utilization` from that, not from idle load.

## 5. Evaluation hooks (Tasks 21, 26)

- No per-request `X-Eval-Overrides` header. Ablations are run by restarting the worker with environment flags: `EXTRACT_SEND_IMAGES=never` (text_only), `SECOND_READER=off` (no_second_reader), `GROUNDING_MODE=off` (no_grounding: ungrounded values kept, recorded but never used outside evaluation; the API refuses to start with `GROUNDING_MODE=off` unless `EVAL_MODE=true`).
- `GET /api/v1/config` (admin) returns the non-secret pipeline settings in effect, as a flat JSON object with exactly these keys and lowercase string values:
  `provider` ("local" | "claude"), `models` ({stage: model_id}), `prompt_versions` ({prompt_name: 12-hex}), `extract_send_images` ("always" | "ocr_pages" | "never"), `second_reader` ("always" | "on_doubt" | "off"), `grounding_mode` ("on" | "off"), `ocr_engine` (the engine actually selected at startup: "paddleocr_vl" | "rapidocr"), `review_threshold` (number), `calibration_fitted` (boolean), `llm_concurrency` (number), `private_mode` (boolean), `build_id` (string: `$BUILD_ID` if set at image build, else the first 12 hex of a sha256 over every file of the installed `docintel` package, so a code-only change moves it), `worker_settings_updated_at` (ISO timestamp the worker last published; null until a worker has run). `ocr_engine` is what the OCR service reports on `/healthz`, falling back to the worker's `OCR_ENGINE` env. `eval/run.py` records it in every results file and refuses to run if it does not match the requested ablation.
- `GET /api/v1/files/lookup?sha256=<64 hex>` (admin, 60 per minute per user) returns `{exists, file_id, status, owner_is_caller}` and nothing else: no name, no content, and `sha256` is not in `FileSummary`. 422 on a malformed hash; an erased file reports `exists: false`.
- Evaluation also reads `source` ("text_layer" | "ocr" | "sheet") and `engine` (string or null) on each `pages[]` entry of `GET /invoices/{id}`, and `schema_version` and `prompt_version` on each run of `GET /invoices/{id}/history`.
- `eval/run.py` deletes every file it uploaded at the end of a run (`DELETE /files/{id}`, admin), so the next run does not hit `duplicate_of`.

## 6. Web security headers (Tasks 1, 22, 28)

- Caddy serves both origins' traffic: `/api/*` → api, everything else → `web:3000` (`reverse_proxy`).
- HTML pages get their Content-Security-Policy from the Next.js app (middleware, per-request nonce: `default-src 'self'; script-src 'self' 'nonce-…' 'strict-dynamic'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'`). Caddy sets the strict `default-src 'none'; frame-ancestors 'none'` CSP only on `/api/*` responses, and HSTS, nosniff, Referrer-Policy on everything.

## 7. Visible-text guarantee (ruling R29; Tasks 5b, 8c, 18, 27, 28)

- The parser's hidden-text detection is a best-effort filter, not the guarantee: a PDF can draw one glyph while its ToUnicode map reports another.
- The guarantee lives in the core's `ground` stage (Task 18): for every field and line-item cell grounded on a `text_layer` page, crop the cited line boxes from the stored page PNG, stack them into one strip per document (or send the whole page when most of it is cited), OCR it once with the OCR service's no-rotation mode, and run `ground_field` again on the OCR'd lines. Both agree → keep the value. Disagree → null it with rejected reason `not_visible`, raise `suspicious_content`, route to review.
- OCR service (Task 8c) exposes `POST /ocr?rotation=off` (no rotation retry) for crops.
- `docs/security.md` (Task 28) records the residual: hidden text can still reach the LLM prompt; it cannot reach a stored value.

## 8. Invoices, review, search and reconciliation API (Tasks 19, 20, 21 implement; Tasks 23, 24 consume)

```ts
type FieldName = "invoice_number" | "invoice_date" | "supplier_name" | "customer_name" | "subtotal" | "tax" | "total" | "currency";
interface Evidence { line_id?: string; cell?: string; page_no: number | null; bbox: [number, number, number, number] | null }  // bbox in pixels of the stored page PNG
interface FieldMeta { confidence: number; source: "model" | "human" | "sheet"; evidence: Evidence[]; raw_text: string | null;
  signals: Record<string, number>; rejected: { value: string; reason: string } | null; notes: string[] }
interface Issue { id: string; code: string; severity: "error" | "warning" | "info"; field: string | null; message: string;
  details: Record<string, unknown>; resolved_at: string | null }
interface LineItem { position: number; description: string | null; quantity: string | null; unit_price: string | null; amount: string | null;
  meta: { evidence: Evidence[]; notes: string[]; confidence?: number } }
type ReviewStatus = "auto_approved" | "needs_review" | "approved" | "rejected";
interface InvoiceSummary { id: string; invoice_number: string | null; invoice_date: string | null; supplier_name: string | null;
  total: string | null; currency: string | null; review_status: ReviewStatus; needs_review: boolean;
  issue_counts: { error: number; warning: number; info: number }; file_id: string; created_at: string }
interface InvoiceDetail extends InvoiceSummary {
  customer_name: string | null; subtotal: string | null; tax: string | null;
  line_items: LineItem[]; field_meta: Partial<Record<FieldName, FieldMeta>>; issues: Issue[];
  document: { id: string; file_id: string; page_from: number; page_to: number; doc_type: string };
  pages: { page_no: number; width: number; height: number }[];  // the document's pages, for the viewer
  version: number }
```
Money values are decimal STRINGS on the wire, never JSON numbers (ruling R46): exactly 2 decimals unless the stored value has more significant decimals (NUMERIC(18,4): "250.00", "12.3456", "0.125" stays "0.125" → rendered "0.125"); i.e. quantize to max(2, significant decimals) after stripping trailing zeros. One shared helper `docintel.money.to_wire(Decimal) -> str` used by every route (invoices, search, reconciliation, stats).

- `GET /api/v1/invoices?file_id=&needs_review=&review_status=&supplier=&date_from=&date_to=&limit=&offset=` → `{ items: InvoiceSummary[], total }` (viewer).
- `GET /api/v1/invoices/{id}` → `InvoiceDetail` (viewer). 404 `{code:"not_found"}`.
- `PATCH /api/v1/invoices/{id}` (reviewer) header `If-Match: <version>` required (428 `{code:"precondition_required"}` if missing; 409 `{code:"version_conflict"}` if stale); body `{ fields?: Partial<Record<FieldName, string | null>>, line_items?: LineItem[] }` (values as strings; null clears) → 200 `InvoiceDetail` with version+1, corrected fields `source:"human"`, confidence 1.0, issues re-validated. `line_items`, when present, is a whole-list replace keyed by `position` (lines omitted are deleted and recorded as corrections; an all-null new line is 422). Every correction also re-checks duplicates on the counterpart invoices under the old and new keys (ruling R47).
- `POST /api/v1/invoices/{id}/approve` and `/reject` (reviewer) require header `If-Match: <version>` (ruling R45: 428 if missing, 409 `version_conflict` if stale, so nobody approves values changed after their page loaded) → 200 `InvoiceDetail` with version+1; approve with an open error-severity issue → 409 `{code:"open_errors"}`.
- `InvoiceDetail` also carries `review_threshold: number` (the server's REVIEW_THRESHOLD) so the UI's confidence bands match the server's `low_confidence` issues.
- `GET /api/v1/invoices/{id}/history` → `{ corrections: { field_path, old_value, new_value, user_email, created_at }[], runs: { id, provider, model, prompt_version, created_at, usage: { input_tokens, output_tokens, cost_usd: string | null, latency_ms } }[] }` newest first (viewer).
- `GET /api/v1/files/{id}/pages/{n}/image` → `image/png`, `Cache-Control: private, no-store` (viewer).
- `GET /api/v1/search?q=&mode=hybrid|keyword|semantic|smart&supplier=&date_from=&date_to=&min_total=&max_total=&currency=&status=&limit=&offset=` → `{ items: (InvoiceSummary & { matched: "exact_id" | "keyword" | "semantic" | "both" | "trigram" | null })[] (`matched: null` = the hit came from filters only, no text query), total, parsed: ParsedQuery | null, smart_limited?: boolean }` where `total` = number of ranked candidates (not a match count) and `ParsedQuery = { semantic_query, supplier, date_from, date_to, min_total, max_total, currency }` (viewer).
- `POST /api/v1/reconciliations` body `{ left_file_id, right_file_id }` → 201 `{ id }` (reviewer); `GET /api/v1/reconciliations/{id}` → `{ id, left_file_id, right_file_id, created_at, summary: { match, mismatch, missing_left, missing_right }, items: { left_id, right_id, outcome, diffs: Record<string, [string|null, string|null]>, notes: string[] }[] }` (viewer).
- `GET /api/v1/stats` → `{ straight_through_rate, review_rate, corrections_by_field: Record<string, number>, stage_latency_ms: Record<string, { p50: number, p95: number }>, cost_usd_per_document: string | null, documents_by_status: Record<string, number> }` (viewer).

## 9. Review-workflow additions (ruling R53, from the Fable UI review; Tasks 18, 21b implement; UI fix round 2 consumes)

- `InvoiceSummary` gains `version: number` (for bulk approve with If-Match) — Task 21b.
- `GET /api/v1/invoices` gains `issue_code=` (open issues with that code) and keeps `needs_review=true`, `file_id=`; ordering for the review queue: `needs_review` first, then oldest `created_at` — Task 21b.
- Issues: `field` for a line issue is `line_items[<position>].<column>` (stored 1-based position) or `line_items[<position>]` for row-level; `details` always carries the numbers the UI needs to write a sentence (e.g. `{ expected, actual }` for arithmetic, `{ confidence, threshold }` for low_confidence, `{ original_invoice_id }` for duplicates). The UI writes the human sentence from `code` + `details`; `message` stays a developer string — Task 21b (validation/rules.py).
- `PATCH /api/v1/invoices/{id}` accepts `confirm: string[]` (field paths): each confirmed field keeps its value, becomes `source: "human"`, confidence 1.0, writes a correction row with old == new and resolves that field's low_confidence / ungrounded issues. Same If-Match rules — Task 21b.
- `GET /api/v1/invoices/{id}/history` gains `decisions: { action: "approve" | "reject" | "correct", user_email, created_at, reason: string | null }[]` (from audit_log), and approve/reject accept optional `{ reason }` (≤ 500 chars) — Task 21b.
- `GET /api/v1/stats` gains `invoices_total`, `review_backlog: { count, oldest_created_at | null }`, `failures_by_code: Record<string, number>`, `cost_usd_total: string | null` — Task 21b.
- `FileSummary` gains `invoice_counts: { total, needs_review, approved, rejected }` (`approved` counts approved + auto_approved, so the four add up to `total`) and `documents_failed: number` — Task 18 (api/files.py).
- Refused or timed-out extraction: the pipeline persists an EMPTY invoice for that document (all fields null, `review_status: "needs_review"`, a `missing_field` error per required field, note `extraction_refused` or `extraction_failed`), so `DocumentSummary.invoice_id` is set and a reviewer can enter the values by hand against the page images — Task 18.
- Not adopted (UI-only alternatives instead): `rejected.evidence`; `GET /stats?since=&until=`; export API (the UI offers CSV download of the listed rows).
