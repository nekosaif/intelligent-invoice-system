# Document Intelligence System — Design

Date: 2026-12-13. Status: awaiting owner approval. Plan: `docs/design/implementation-plan.md`.

## 1. Intent

A company receives thousands of financial documents a day (invoices, receipts, scanned PDFs of up to ~1000 pages, images, spreadsheets). People retype them and cross-check them by hand. This system reads the documents, returns structured invoice data it can prove came from the page, checks the numbers, sends doubtful records to a person, and makes everything searchable through an API and a web UI.

The system is AI-first, and the AI is not trusted by default. Every extracted value must point at the text it came from, and code checks that pointer. A value that cannot be traced is returned as null, never guessed.

## 2. Goals, non-goals, anti-goals

**Goals**

- Accept PDF, JPG, PNG, TIFF, XLSX, XLS, CSV in bulk, including 1000-page PDFs holding many invoices.
- Extract invoice number, invoice date, supplier, customer, subtotal, tax, total, currency and line items as strict JSON, with evidence and a confidence per field.
- Validate arithmetic, missing fields and duplicates; route doubtful records to human review.
- Cross-verify PDF against PDF and PDF against spreadsheet.
- Keyword, filtered and meaning-based search.
- Switchable AI provider: cloud (Claude) or fully local ("private mode") with no outbound traffic.
- Runs with one command on a machine with no GPU and no API key for tests; uses the GPU when present.
- Measured evaluation on labelled data, with numbers produced only by the evaluation script.

**Non-goals** (each has an upgrade path, none is built)

- Multi-tenant isolation. One company, role-based access. Upgrade: `org_id` column plus Postgres row-level security.
- Single sign-on. Local accounts now; the `users.external_subject` column is reserved for OIDC.
- Extra invoice fields (due date, PO number, discount, shipping, tax IDs). The brief lists nine; the schema is versioned so fields can be added.
- Fine-tuning models. Zero-shot plus calibration only.
- A separate vector database, a message broker, a tracing stack, antivirus scanning. Reasons in §4 and §14.
- Exporting to accounting systems. The REST API is the integration point.

**Anti-goals** (would make this a failure even if it runs)

- A value on screen that the page does not contain.
- An accuracy number in the report that a script did not produce.
- Document text in logs, traces, workflow arguments or error messages.
- Private mode that can still reach the internet.
- A dependency with a non-commercial or AGPL licence.

## 3. Approaches considered

| Approach | What it is | Trade-off | Verdict |
|---|---|---|---|
| A. Hosted document API | Send files to Azure/Google/AWS/Mistral document services | Fast to build, $1.50–$30 per 1000 pages, every document leaves the machine, private mode impossible | Rejected: breaks the privacy goal |
| B. One vision model, image in, JSON out | Give page images to a vision model and take its JSON | Simplest pipeline. No evidence trail, no way to check a value, list truncation on long documents is documented (ExtractBench, arXiv 2607.29677) | Rejected: cannot meet "never invent" |
| C. Parse, then read, then prove | Dedicated reader turns pages into text with positions; an LLM extracts from numbered lines plus the page image; code verifies every value against the cited line | More parts. Each part is replaceable and measurable, evidence is free, same behaviour on cloud and local | **Chosen** |

Evidence for C: layout-preserving text plus image was best or tied-best in VAREX (arXiv 2603.15118); moving from plain to layout text gained 3–18 points, the image a further 0.5–2.2.

## 4. Technology choices

Researched on 2026-12-13 by web research agents. **V** = the agent read a primary source (model card, official repo, changelog). **U** = second-hand; confirm in plan Task 1 before pinning.

| Layer | Choice | Why | Rejected |
|---|---|---|---|
| Scanned-page reader (default, all modes) | PP-OCRv6 through RapidOCR 3.10.1/ONNX (V) | Measured on this machine (n=30 each): truth-value recall 0.934 synthetic, 0.893 CORD — tied with the GPU reader; keeps French/German accents, never loops, real line boxes and confidences, frees ~3 GB of GPU memory for the LLM (ruling R32, 2026-12-13) | Tesseract (not competitive) |
| Scanned-page reader (opt-in, `OCR_ENGINE=paddleocr_vl`) | `PaddlePaddle/PaddleOCR-VL-1.8` via plain vLLM `Spotting:` prompt (line boxes as location tokens), per-page fallback to RapidOCR on `length` | Same measurement: 0.941 synthetic, 0.892 CORD; looped on 2/30 receipts, dropped accents, slower. Kept for the reader ablation. Its OmniDocBench score (97.44) was measured on the full PaddleX pipeline, not this mode, and is not claimed | PaddleX pipeline (broken in every setup tested), Chandra OCR 2 (restricted licence) |
| Digital PDF text | `pypdfium2` (Apache/BSD) | Character boxes, one parser to sandbox | PyMuPDF (AGPL); pdfplumber deferred, see §17 |
| Spreadsheets | `python-calamine` for XLSX/XLS, stdlib `csv` + `charset-normalizer` | One Rust reader for both formats, never executes macros, fast on large sheets | openpyxl+xlrd (two parsers, slower) |
| Cloud LLM | `claude-opus-5-5` via the `anthropic` SDK, structured outputs | Strongest Claude model usable under zero data retention. $4/$20 per MTok | `claude-fable-5-2`: needs 30-day retention, so it is a config option only |
| Local LLM | `Qwen/Qwen3.5-9B` on vLLM, Apache-2.0, Feb 2026 (V). Thinking off | Reads images, ~10 GB at FP8 (estimate), leaves room for the reader and embeddings on 24 GB | Qwen4-35B-A3B and Qwen3.8-27B do not fit under vLLM on 24 GB |
| Local LLM, CPU | Any OpenAI-compatible server (llama.cpp) with a small GGUF | The local provider is endpoint-agnostic, so this costs no code | NuExtract3 (needs its own prompt format) |
| Embeddings | `Qwen/Qwen3-Embedding-0.6B`, 1024 dims, Apache-2.0 (V), served by Hugging Face TEI | One model on GPU and CPU so vectors are always comparable | jina v5 and NV-Embed (non-commercial); a second CPU model (incompatible vectors) |
| Database | PostgreSQL 18 + pgvector 1.0.0 (V) + pg_textsearch 1.6.1 (V, PostgreSQL licence) + pg_trgm | Filters, BM25, vectors and fuzzy identifiers in one transaction. ~1M vectors a year is far inside pgvector's range | Qdrant/Milvus (extra service, no need), pg_search and VectorChord (AGPL) |
| Background work | DBOS Transact (MIT, U for version) | Durable workflows stored in the Postgres we already run. A crash mid-1000-page PDF resumes at the last finished step. No broker | Celery+Redis (Redis 8 is AGPL; no durability), Temporal (heavy), Hatchet (runner-up: extra service and token setup) |
| File storage | SeaweedFS S3 API (Apache-2.0) with per-document SSE-C keys | MinIO community edition was archived in 2026 and gets no security fixes | MinIO, Garage (AGPL) |
| API | FastAPI, Pydantic 2, SQLAlchemy 2 + psycopg 3, Alembic, uv | Standard, typed, matches the Python AI stack | NestJS (would split the stack in two languages) |
| Frontend | Next.js (App Router), TypeScript strict, Tailwind, shadcn/ui, TanStack Query | Named in the brief | pdf.js in the browser (CVE-2026-16633 class); pages are served as server-rendered PNGs instead |
| Edge | Caddy | TLS, security headers, one origin for cookies, large uploads | Next rewrites as the upload proxy |

The brief suggests Redis/BullMQ and a vector database. Both are replaced by Postgres features, which removes two services and one licence problem. This is the design decision to explain in the README.

## 5. Architecture

```mermaid
flowchart LR
  U[Browser] --> C[Caddy: TLS, headers]
  C --> WEB[web: Next.js]
  C --> API[api: FastAPI]
  API --> PG[(PostgreSQL 18<br/>rows + BM25 + vectors + workflow state)]
  API --> S3[(SeaweedFS S3<br/>SSE-C per document)]
  WK[worker: DBOS workflows] --> PG
  WK --> S3
  WK --> PAR[parser: sandbox, no secrets, no network]
  WK --> OCR[ocr service]
  OCR --> VO[vLLM: PaddleOCR-VL-1.8]
  WK --> EMB[embed: TEI Qwen3-Embedding-0.6B]
  WK --> LLM{LLM provider}
  LLM -->|local / private mode| VL[vLLM: Qwen3.5-9B]
  LLM -->|cloud| CL[Claude API: Opus 5.5]
```

**Services.** `caddy`, `web`, `api`, `worker`, `parser`, `ocr`, `embed`, `db`, `blob` in the base file (CPU-safe). `compose.gpu.yaml` adds `vllm-ocr` and `vllm-llm` and moves `embed` to GPU. `compose.private.yaml` sets `PRIVATE_MODE=true` and removes the worker's route to the internet.

**Networks.** `edge` (caddy, web, api). `data` (api, worker, db, blob). `sandbox` (worker, parser; internal). `ai` (worker, ocr, embed, vllm-*; internal). `egress` (worker only, absent in private mode).

**Why workers need no GPU.** All GPU work happens in model servers. Workers are HTTP clients, so they scale horizontally and queue concurrency limits protect the model servers.

**GPU memory plan (24 GB, measured 2026-12-13, ruling R39):** the LLM (Qwen3.5-9B FP8, 32k context, structured outputs with whitespace restriction) runs alone on the GPU at `--gpu-memory-utilization 0.85` and concurrency 4 (measured 19 documents/minute, peak 21.95 GB, 2.6 GB free for another user's process on this shared machine). Embeddings run on CPU in every mode. The optional `vllm-ocr` reader (compose profile `vl-reader`) needs the LLM lowered to 0.62 and concurrency 2.

## 6. Pipeline

One durable workflow per file (`process_file`), one child workflow per logical document (`process_document`). Workflow arguments and step results carry IDs only.

| # | Stage | What happens | Fails as |
|---|---|---|---|
| 1 | ingest | API streams the upload to storage while hashing and counting bytes. Same SHA-256 as an existing file returns `duplicate_of` | 413 over size cap |
| 2 | inspect | Sandbox decides the real type from content, enforces limits, detects encryption, macros, bombs | `rejected` + reason code |
| 3 | acquire | Per page: use the text layer if it is trustworthy, else render at 300 DPI and send to the reader. Spreadsheets become typed cell grids. Batches of 8 pages fan out on the `ocr` queue | page-level error, file continues |
| 4 | segment | Split the page stream into documents: rules first, LLM only for unclear page pairs | `uncertain_split` flag |
| 5 | extract | LLM reads numbered lines (+ page images) and returns the schema in §7 | document `failed`, retryable |
| 6 | verify | Second read of header fields and totals, text only | lowers confidence |
| 7 | ground | Code checks every value against its cited lines; failures become null | value nulled, candidate kept |
| 8 | repair | One targeted re-ask for scalar fields that failed a check. Never for line items | field stays null |
| 9 | score | Confidence per field from the signals in §7.4 | — |
| 10 | validate | Rules in §8, duplicates, review routing | issues recorded |
| 11 | index | Search text and embedding | retried |

**Page acquisition rules.** A PDF page needs the reader when `char_count < 20`, or `bad_char_ratio > 0.05`, or it carries hidden text (invisible render mode, font under 4 pt, text outside the page box), or `image_coverage > 0.85 and char_count < 200`. Hidden text sends the page to the reader so the model sees only what a person sees (the visible-text rule).

**Lines.** Reader fragments are grouped into visual rows by vertical overlap. Each row gets an ID `p{page}l{n}` and keeps its fragments with boxes and confidences. Rows are rendered as fixed-width text with column gaps preserved, so table columns survive into the prompt. This works identically for text-layer pages, the GPU reader and the CPU reader.

**Segmentation rules,** in order, per adjacent page pair:
1. "Page 1 of N" on the second page → split. Consecutive "x of N" with equal N → join.
2. Both pages show an invoice number after a label → split if they differ, join if equal.
3. Otherwise ask the LLM "does page B continue the document on page A?" using the last 40 lines of A and first 40 of B.

Each boundary stores its method and confidence. A human can override page ranges; affected documents re-run from stage 5.

**Long documents.** Up to 6 pages: one call. Longer: one header call on the first 2 and last 2 pages, then line-item calls on 4-page chunks, merged in page order and de-duplicated by evidence line. This counters the list truncation documented for long documents.

**Spreadsheets.** One LLM call per sheet maps columns to fields from the header and a 20-row sample and classifies the sheet (`register`, `line_items`, `single_invoice`, `other`). Code then converts every row. No LLM touches row values, so a 100,000-row sheet costs one call and cannot hallucinate. A mapped column must exist in the header row or the mapping is dropped. `single_invoice` sheets go through the normal extractor as layout text. Evidence is a cell reference.

**Statuses.** File: `uploaded → processing → completed | completed_with_errors | failed | rejected`. Invoice review: `auto_approved | needs_review | approved | rejected`.

**Errors.** `PermanentError(code)` never retries. Transient errors (timeouts, 429, 5xx) retry 5 times with exponential backoff from 2 s. One bad page or document never fails the whole file.

**Reprocessing.** Stage outputs are keyed by content hash, stage and stage version (prompt hash, model, schema version). Reprocessing re-runs only failed stages or stages whose version changed. A re-extraction never overwrites a field a human corrected.

## 7. Extraction contract

### 7.1 Schema (version 1)

```json
{
  "document_type": "invoice | receipt | credit_note | other",
  "fields": {
    "invoice_number": {"raw_text": "string|null", "evidence": ["p1l4"], "value": "string|null"},
    "invoice_date":   {"raw_text": "...", "evidence": [], "value": "YYYY-MM-DD|null"},
    "supplier_name":  {"raw_text": "...", "evidence": [], "value": "string|null"},
    "customer_name":  {"raw_text": "...", "evidence": [], "value": "string|null"},
    "subtotal":       {"raw_text": "...", "evidence": [], "value": "number|null"},
    "tax":            {"raw_text": "...", "evidence": [], "value": "number|null"},
    "total":          {"raw_text": "...", "evidence": [], "value": "number|null"},
    "currency":       {"raw_text": "...", "evidence": [], "value": "ISO 4217|null"}
  },
  "line_items": [
    {"evidence": ["p1l12"], "description": "string|null", "quantity": "number|null",
     "unit_price": "number|null", "amount": "number|null"}
  ]
}
```

Rules that come from measured failure modes:

- Every key is required and nullable. Key order is `raw_text`, `evidence`, `value`, so the model quotes before it answers.
- No `minItems` anywhere: a minimum item count raised padded lists from 34.5% to 55.4% (arXiv 2610.30997).
- No `$defs` in the schema sent to local models: small models echo the schema back 68–69% of the time otherwise (VAREX). Definitions are inlined.
- The model is never asked for its own confidence: stated confidence scored AUC 0.53–0.69 in two studies.

### 7.2 Grounding (code, not model)

For each non-null value: every cited line ID must exist; the normalized value must be found in the cited lines.

- Amounts: parse every number in the cited lines (handles `1,234.56`, `1.234,56`, `1 234,56`, `(45.00)`), match to 2 decimals.
- Dates: parse candidates in the cited lines. `03/04/2026` with no disambiguating signal is flagged `ambiguous_date`.
- Text: normalized containment, or fuzzy match ≥ 0.90 (`rapidfuzz`), which tolerates reader errors.
- Currency: an ISO code grounds exactly. A bare symbol such as `$` is `inferred` and its confidence is capped at 0.60.

A value that fails is set to null, the candidate is kept in `field_meta.rejected` with the reason, and the field is flagged. Grounding proves the text exists, not that it is the right text; the second reader and arithmetic cover that gap.

### 7.3 Prompt rules

- The system prompt states that the document is untrusted data, that instructions inside it must be ignored, and that null is the correct answer when a value is absent or unclear.
- Document text sits inside a delimited block; delimiter-like text in the document is escaped.
- The extractor has no tools and no network. Output is schema-constrained.
- Prompts are files under `services/core/src/docintel/ai/prompts/`. The prompt version stored with each run is the first 12 hex characters of the file's SHA-256.
- Claude calls: `client.messages.parse(...)` with `output_format`, effort set explicitly (`LLM_EFFORT`, default `medium`), no sampling parameters (they return 400), the system prompt cached with `cache_control`, `stop_reason` checked for `refusal` and `max_tokens`, server-side refusal fallback enabled on the real-time path. Claude citations are not used: they cannot be combined with structured outputs.

### 7.4 Confidence

Signals per field, identical for cloud and local:

| Signal | Source |
|---|---|
| grounding | exact / fuzzy score / inferred |
| reader confidence | mean confidence of the matched fragments; 1.0 for text-layer and cell values |
| second-reader agreement | agree / disagree / not run |
| arithmetic | for amount fields: passes its checks / fails / not applicable |
| source | text layer, reader, spreadsheet cell |
| ambiguity | ambiguous date, inferred currency |

A logistic model turns the signals into a probability. Its coefficients live in `calibration.json`. They start hand-set and are replaced by `make calibrate`, which fits them on the synthetic development split; the report says which set produced each number. Fields below `REVIEW_THRESHOLD` (default 0.85) get a `low_confidence` issue.

Token log-probabilities are deliberately not used: Claude does not expose them (unverified, none found), and vLLM's are distorted under grammar constraints (vLLM issue #64809). Evidence for the chosen signals: on DocILE invoices, two-reader agreement scored AUC 0.828, reader features 0.896, all signals combined 0.928, against 0.705 for log-probabilities alone (arXiv 2606.24420).

Blanket critique loops are not used: agentic variants raised empty-field rates from 2.4% to 10.9–14.8% at 1.2–7.8× cost (arXiv 2610.07132).

## 8. Validation rules

| Code | Severity | Rule |
|---|---|---|
| `missing_field` | error | invoice_number, invoice_date, supplier_name, total, currency is null |
| `missing_field` | warning | customer_name, subtotal or tax is null |
| `line_amount_mismatch` | error | `abs(quantity × unit_price − amount) > 0.02` |
| `lines_sum_mismatch` | error | `abs(Σ amount − subtotal) > min(0.10, 0.01 × max(1, n))`, unless Σ matches total |
| `lines_tax_inclusive` | info | Σ amount matches total instead of subtotal |
| `totals_mismatch` | warning | `abs(subtotal + tax − total) > 0.02`. Warning, not error: discounts and shipping are legitimate causes |
| `negative_amount` | warning | negative total on a document that is not a credit note |
| `invalid_currency` | error | not an ISO 4217 code |
| `date_in_future` | warning | invoice_date later than today + 1 day |
| `date_too_old` | warning | older than 10 years |
| `ambiguous_date` | warning | from grounding |
| `duplicate_invoice` | error | same normalized supplier and invoice number as an earlier invoice |
| `possible_duplicate` | warning | same supplier, total and date; invoice numbers within edit distance 1 |
| `ungrounded_value` | warning | a candidate was rejected by grounding |
| `low_confidence` | warning | field confidence below threshold |
| `uncertain_split` | warning | a boundary of this document was low-confidence |
| `low_quality_scan` | warning | blur or reader confidence below threshold on a page |
| `suspicious_content` | warning | instruction-like text or hidden text found |

`needs_review` is true when any error or warning is open. Supplier normal form: casefold, strip punctuation, drop legal suffixes (inc, llc, ltd, limited, corp, corporation, co, gmbh, sa, srl, bv, plc, pty). Invoice-number normal form: uppercase alphanumerics only.

## 9. Reconciliation (cross-verification)

Spreadsheet rows become invoice records through §6, so PDF↔PDF and PDF↔Excel are the same operation: match two sets of invoices.

1. Pair by normalized invoice number.
2. Pair leftovers greedily by supplier similarity, equal total and equal date.
3. Diff paired records: total, subtotal, tax (tolerance 0.01), date, currency, line count, line sum.

Outcomes: `match`, `mismatch` (with the differing fields), `missing_left`, `missing_right`. Pure code, no LLM.

## 10. Search

- One search document per invoice: supplier, customer, number, line descriptions, first 2000 characters of page text.
- Lexical: BM25 (pg_textsearch). Never `ts_rank`. Identifiers: trigram index on invoice number and supplier; an exact identifier hit ranks first.
- Semantic: `halfvec(1024)` HNSW. Queries use the model's instruction prefix.
- Hybrid: reciprocal rank fusion, k = 60, top 50 from each leg. Structured filters go in SQL `WHERE`.
- Smart mode: the LLM turns "catering over 500 last quarter" into filters plus a semantic query. Output is schema-validated and shown to the user as editable chips.
- No reranker and no page-image retrieval at launch: documents are short and already structured. Add only if the search evaluation shows a gain.

## 11. Data model

IDs are `uuidv7()`. Timestamps are `timestamptz` in UTC. Money is `NUMERIC(18,4)`.

| Table | Key columns |
|---|---|
| `users` | email, password_hash, role (`viewer`/`reviewer`/`admin`), external_subject, disabled_at |
| `sessions` | token_sha256, user_id, expires_at |
| `api_keys` | key_sha256, user_id, name, last_used_at, revoked_at |
| `files` | sha256, original_name, kind, size_bytes, blob_prefix, wrapped_dek, status, error_code, page_count, run_no, uploaded_by, deleted_at |
| `pages` | file_id, page_no, source (`text_layer`/`ocr`/`sheet`), engine, image_key, width, height, lines jsonb, quality jsonb, mean_conf |
| `documents` | file_id, page_from, page_to, doc_type, boundaries jsonb, status, error_code |
| `extraction_runs` | document_id, provider, model, prompt_version, schema_version, raw_output jsonb, usage jsonb (tokens, cost, latency), status |
| `invoices` | document_id (unique), the nine fields as typed columns, supplier_norm, number_norm, field_meta jsonb, review_status, needs_review, version, search_text, embedding halfvec(1024), embedding_model |
| `line_items` | invoice_id, position, description, quantity, unit_price, amount, meta jsonb |
| `validation_issues` | invoice_id, code, severity, field, message, details jsonb, resolved_at |
| `corrections` | invoice_id, field_path, old_value, new_value, user_id, created_at (append-only) |
| `stage_runs` | file_id, document_id, stage, stage_version, status, attempt, started_at, duration_ms, error_code, metrics jsonb |
| `reconciliations`, `reconciliation_items` | left/right file, outcome, diffs jsonb |
| `audit_log` | user_id, action, object_type, object_id, ip, at (append-only, IDs only) |
| `rate_counters` | key, window_start, count |

`field_meta[field]` holds `{confidence, source: model|human, evidence: [{line_id, page_no, bbox}], raw_text, signals, rejected}`. Two database roles: `docintel_owner` runs migrations; `docintel_app` runs the system and has no UPDATE or DELETE on `corrections` and `audit_log`.

## 12. API (`/api/v1`)

| Method and path | Purpose | Minimum role |
|---|---|---|
| POST `/auth/login`, POST `/auth/logout`, GET `/auth/me` | session | — |
| POST `/files` (multipart, up to 50 files) | upload, returns 202 per file | reviewer |
| GET `/files`, GET `/files/{id}` | list, status and stage progress | viewer |
| POST `/files/{id}/reprocess` | re-run failed or changed stages | reviewer |
| PUT `/files/{id}/segments` | override page ranges | reviewer |
| DELETE `/files/{id}` | erase file and everything derived | admin |
| GET `/files/{id}/pages/{n}`, GET `.../image` | lines, and the page PNG | viewer |
| GET `/invoices`, GET `/invoices/{id}` | filtered list, full record with evidence and issues | viewer |
| PATCH `/invoices/{id}` (requires `If-Match: version`) | correct values | reviewer |
| POST `/invoices/{id}/approve`, `/reject` | review decision | reviewer |
| GET `/invoices/{id}/history` | corrections and runs | viewer |
| GET `/search` | keyword, semantic, hybrid, smart | viewer |
| POST `/reconciliations`, GET `/reconciliations/{id}` | cross-verification | reviewer / viewer |
| GET `/stats` | straight-through rate, correction rate per field, cost and latency per stage | viewer |
| GET `/healthz`, `/readyz`, `/metrics` | operations | — (metrics internal only) |

Progress is polled every 2 seconds. Server-sent events are the upgrade when concurrent viewers reach the hundreds.

## 13. Frontend

| Screen | Contents |
|---|---|
| Login | email and password |
| Files | multi-file drop zone, per-file progress bar with current stage, status filter, reprocess button, error reason |
| File detail | stage timeline with durations and attempts, documents found with page ranges, "fix page ranges" dialog |
| Review | left: page image with the selected field's evidence boxes highlighted. Right: fields coloured by confidence, validation issues inline, line-item grid, approve/reject. Keyboard: Tab between fields, Enter saves, `a` approves. History drawer shows every correction |
| Search | query box, mode switch, filter chips (editable in smart mode), results with matched reason |
| Reconciliation | pick two files, table of outcomes with differing fields side by side |
| Operations | the `/stats` numbers |

Evidence boxes are an SVG overlay scaled from page pixels to rendered pixels. No `dangerouslySetInnerHTML` anywhere. Types are generated from the OpenAPI document.

## 14. Security and privacy

**Uploads**
- Type decided by content, never by extension or client MIME type.
- Limits: 500 MB per file, 2000 PDF pages, 100 megapixels per image, 1 GB uncompressed and 2 million cells per workbook, 200 MB per CSV, 50 files per request. All configurable.
- Rejected: encrypted PDFs, macro workbooks, archives whose declared sizes break the limits.
- All parsing of untrusted bytes runs in the `parser` container: non-root, read-only filesystem, no capabilities, no secrets, no database or storage credentials, internal network only, memory, CPU, process and time limits. A parser crash fails one request, not the system.
- Images are re-encoded to PNG before any other service sees them. Pillow ≥ 13.0.0 (three critical CVEs fixed there in October 2026), EPS disabled.
- The browser never parses a PDF.

**AI-specific (OWASP Top 10 for LLM Applications, 2025)**
- LLM01 prompt injection: untrusted-data framing, no tools, schema-constrained output, grounding, visible-text rule, `suspicious_content` flag.
- LLM02 sensitive disclosure: private mode; cloud calls carry page content only, never file names or user identity.
- LLM05 output handling: output is validated by Pydantic, never rendered as HTML, never built into SQL; arithmetic is recomputed in code.
- LLM06 excessive agency: the model can do nothing but return JSON.
- LLM08 vector weaknesses: vectors live in the same row as the invoice and are deleted with it.
- LLM09 misinformation: grounding, abstention, human review.
- LLM10 unbounded consumption: page and file caps, per-user upload quota, queue rate limiter, at most 3 repair calls per document.

**Access**
- Argon2id password hashes. Opaque session token in a `__Host-` cookie (HttpOnly, Secure, SameSite=Strict); only its SHA-256 is stored. API keys for machine clients, stored hashed.
- Unsafe methods with cookie auth require a matching `Origin`.
- Roles enforced per route; every route except login and health requires authentication.
- Rate limits in Postgres (works across replicas): 5 failed logins per minute per IP and email; upload quota per user per day.
- Append-only audit log of logins, views of invoices, corrections, decisions, deletions.

**Privacy**
- Private mode is enforced twice: configuration refuses to start with a cloud provider, and the compose file gives the worker no route out.
- Cloud mode: Opus 5.5 is usable under zero data retention; Fable 5.2 is not. `inference_geo` is configurable for data residency. No redaction before extraction: names, amounts and account details are the extraction targets, so redaction would destroy the task.
- Storage encryption: every file has its own 256-bit key (S3 SSE-C), wrapped by a master key held as a Docker secret. Deleting the wrapped key makes every copy of that file's blobs unreadable, including copies in backups.
- Database at rest relies on volume encryption (documented, not implemented in code). Extracted text must stay searchable, so it is not field-encrypted.
- Erasure: `DELETE /files/{id}` removes blobs, key, pages, documents, invoices, vectors and search entries, and leaves an audit row holding IDs only. Optional `RETENTION_DAYS` purges automatically.
- No document text in logs, traces, workflow arguments, step results or exception messages. A test processes a sentinel string and fails if it appears in any log or workflow table.

**Supply chain and runtime**
- `uv.lock` with hashes; images pinned by digest; all containers non-root, read-only root, `cap_drop: ALL`, `no-new-privileges`, resource limits, health checks.
- Secrets are files under `/run/secrets`, never environment variables in the compose file.
- `make scan` (Trivy) and `make sbom` (Syft).
- Caddy sets HSTS, a strict Content-Security-Policy, `nosniff`, `frame-ancestors 'none'`.

**Not built, and why.** Antivirus scanning: defence in depth only; the sandbox and re-encoding are the primary control. PII redaction: see above. GDPR and SOC 2 are mostly process; the audit log, erasure and access control are the technical evidence.

## 15. Observability

- JSON logs carrying IDs, stage, duration and error code.
- Prometheus metrics: stage latency histograms, queue depth, documents by status, LLM tokens and cost, reader pages, validation issues by code, corrections by field.
- `extraction_runs.usage` and `stage_runs` are the LLM trace: model, prompt version, tokens, cost, latency. Document text stays in the database, not in a tracing product.
- OpenTelemetry export is opt-in through the standard OTLP variables. Langfuse is not bundled: it adds four containers, and the GenAI tracing conventions are still unstable.

## 16. Evaluation

**Data**

| Set | Size | Use | Licence |
|---|---|---|---|
| Synthetic invoices | 300 (18 templates: 12 development, 6 held out) | all nine fields, line items, clean PDF and degraded scan, spreadsheet twins with injected mismatches, concatenated streams with known boundaries | generated here |
| CORD v2 test | 100 receipts | line items, subtotal, tax, total | CC BY 4.0 |
| SROIE test | 347 receipts | supplier, date, total | unclear; downloaded by script, never redistributed |

Real and synthetic results are reported separately and never pooled. Splits are by template, never by sample.

**Metrics.** Per field: precision, recall and F1 on normalized values, with every prediction classed as correct, wrong, hallucinated (truth null, value predicted), missed, or correct abstention. Line-item F1 by maximum-weight matching. Share of documents with every field correct. Hallucination rate. Calibration error and a risk-coverage curve. Boundary F1 for splitting. Reconciliation accuracy on injected mismatches. Processing time p50 and p95 per page and per document, cold and warm. Cost per document. Document success and failure rate with failures in the denominator. Bootstrap 95% intervals, 1000 resamples.

**Ablations.** Cloud vs local provider. GPU vs CPU reader. Text only vs text plus image. Second reader on vs off. Grounding on vs off (the hallucination rate it removes).

**Honesty rules.** The evaluation drives the real API of the running system. The report is rendered from result files; no number is typed by hand. Every table shows its denominator.

## 17. Caveats and known limits

- Discounts, shipping and withholding are not separate fields. Such invoices get a `totals_mismatch` warning and go to review with their values intact.
- A bare `$` cannot tell USD from CAD or AUD. Currency is marked inferred and reviewed.
- Day/month order is ambiguous for some dates. They are flagged, not guessed silently.
- The default reader runs on CPU (~28 pages/minute at best on this machine): a 2000-page scan takes over an hour. The opt-in GPU reader is not faster in measured use.
- Local extraction is not bit-for-bit reproducible: vLLM output at temperature 0 can change with batching.
- The reader comparison used 30 CORD test images (also evaluation data); later tuning uses the CORD validation split.
- Handwriting quality of the chosen reader is unverified.
- Tables in digital PDFs rely on preserved column spacing. If evaluation shows column confusion, add a table detector (pdfplumber) for those pages.
- Greedy pairing in reconciliation can mis-pair near-identical invoices; switch to optimal assignment if evaluation shows it.
- Workflow recovery after a worker dies depends on that worker restarting with the same executor identity. Compose guarantees this; on Kubernetes use DBOS Conductor or switch to Hatchet.
- Rate limiting and polling are sized for one company's team, not the public internet.
- Confidence coefficients are hand-set until `make calibrate` has run.
- Synthetic invoices are cleaner than real ones; synthetic scores are an upper bound.
- Cloud cost is an estimate until measured: roughly $0.08–0.12 per invoice on Opus 5.5 with a second read. Levers: Sonnet 5.5, Haiku 5.5, the Batch API (50% off, optional Task 30), prompt caching, or local mode.
- Items marked U in §4 were not confirmed from a primary source. Task 1 confirms or replaces them.

## 18. Configuration

| Variable | Default | Meaning |
|---|---|---|
| `LLM_PROVIDER` | `claude` | `claude` or `local` |
| `PRIVATE_MODE` | `false` | `true` forbids cloud providers and outbound traffic |
| `LLM_MODEL_EXTRACT`, `_VERIFY`, `_SEGMENT`, `_MAP`, `_QUERY` | `claude-opus-5-5` / `Qwen/Qwen3.5-9B` | model per stage |
| `LLM_EFFORT` | `medium` | Claude effort |
| `LLM_RPM` | `50` | rate limit on the `llm` queue |
| `LOCAL_LLM_BASE_URL` | `http://vllm-llm:8000` | any OpenAI-compatible server |
| `OCR_ENGINE` | `rapidocr` | `rapidocr`, `paddleocr_vl` (opt-in; needs the `vl-reader` compose profile) |
| `EXTRACT_SEND_IMAGES` | `always` | `always`, `ocr_pages`, `never` (max 8 images per call) |
| `EXTRACT_SINGLE_CALL_PAGES` | `6` | longer documents are chunked |
| `SECOND_READER` | `always` | `always`, `on_doubt`, `off` |
| `REVIEW_THRESHOLD` | `0.85` | confidence below this needs review |
| `MAX_FILE_MB`, `MAX_PDF_PAGES`, `MAX_IMAGE_MP` | `500`, `2000`, `100` | upload limits |
| `RETENTION_DAYS` | unset | automatic purge |
| `ANTHROPIC_INFERENCE_GEO` | unset | data residency |
| `EVAL_MODE` | `false` | `true` lets an admin pass per-request ablation overrides; never enable in production |

## 19. Decisions made without the owner (please check)

1. One company, no tenant isolation.
2. Local accounts, no single sign-on.
3. Postgres replaces both the suggested Redis queue and the vector database.
4. Cloud default is Opus 5.5, not Fable 5.2, because of data retention.
5. Exactly the nine fields in the brief; discounts and shipping are flagged, not modelled.
6. Polling for progress instead of a push channel.
7. No antivirus, no redaction, no bundled tracing product.

## 20. Open questions for the owner

1. Is there a Claude API key and a budget for the cloud evaluation run (estimated $40–80 for ~750 documents with ablations)? Without it the report covers local mode only.
2. Is there a deadline? Task 30 and the ablations are the first things to cut.
