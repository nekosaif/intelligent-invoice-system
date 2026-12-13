# Architecture

How the system is put together as it runs today: the services and the networks between them, the pipeline a file goes through, what happens when something fails, and where the security boundaries are. The design behind it is spec §5 and §6 ([design spec](design/design-spec.md)); the interface contracts are in [contracts](design/contracts.md). Module by module detail is in [`services/core/README.md`](../services/core/README.md).

## Services

```mermaid
flowchart LR
  U[Browser] -->|https 127.0.0.1:8443| C[caddy<br/>TLS, security headers]
  C --> WEB[web<br/>Next.js]
  C -->|/api/*| API[api<br/>FastAPI]
  API --> PG[(db: PostgreSQL 18<br/>rows, DBOS queues and workflow state,<br/>BM25, pgvector, pg_trgm)]
  API --> S3[(blob: SeaweedFS S3<br/>SSE-C, one key per file)]
  API -->|query embeddings| EMB[embed<br/>TEI, Qwen3-Embedding-0.6B, CPU]
  WK[worker<br/>DBOS workflows] --> PG
  WK --> S3
  WK --> PAR[parser<br/>sandbox: no secrets, no volumes]
  WK --> OCR[ocr<br/>RapidOCR PP-OCRv6, CPU]
  WK -->|invoice embeddings| EMB
  OCR -.->|OCR_ENGINE=paddleocr_vl,<br/>vl-reader profile| VO[vllm-ocr<br/>PaddleOCR-VL-1.8, GPU]
  WK --> LLM{LLM_PROVIDER}
  LLM -->|local| VL[vllm-llm<br/>Qwen3.5-9B FP8, GPU]
  LLM -->|claude, over egress| CL[Claude API<br/>Opus 5.5]
```

| Service | Image | Role |
|---|---|---|
| `caddy` | `caddy:2.11.9-alpine` | The only published port (`127.0.0.1:8443` by default). TLS from its own local CA, security headers, one origin for the app and the API. Does not forward `/metrics` |
| `web` | built from `web/` | The Next.js review app |
| `api` | `docintel-core` | Auth, upload, invoices, review, search, reconciliation, stats, erasure. Streams uploads into the blob store and enqueues work. Never opens an uploaded file and never calls a language model |
| `worker` | `docintel-core` | Every DBOS workflow: inspection, page reading, splitting, extraction, grounding, validation, indexing, smart-search parsing. Also the supervision loop |
| `migrate` | `docintel-core` | One-off job (`profiles: [tools]`): Alembic, then the DBOS system tables, as `docintel_owner` |
| `parser` | built from `services/parser/` | Opens untrusted bytes: type sniffing, limits, page rendering, text-layer spans, spreadsheet rows |
| `ocr` | built from `services/ocr/` | Reads page images: RapidOCR by default, PaddleOCR-VL through `vllm-ocr` as an option with a per-page RapidOCR fallback |
| `embed` | Hugging Face TEI (CPU) | 1024-dimension embeddings for invoices and search queries |
| `db` | built from `infra/postgres/` | PostgreSQL 18 with pgvector, pg_textsearch and pg_trgm. Database `docintel` for the application, `docintel_dbos` for workflow state |
| `blob` | SeaweedFS 4.57 | S3 API for originals and page PNGs, each encrypted with its file's key |
| `vllm-llm` | vLLM 0.35 (`compose.gpu.yaml`) | Qwen3.5-9B, FP8, 32k context, structured outputs, thinking off |
| `vllm-ocr` | vLLM 0.35 (`compose.gpu.yaml`, profile `vl-reader`) | PaddleOCR-VL-1.8 with the `Spotting:` prompt |

Postgres does the work that a queue broker and a vector database would otherwise do: DBOS keeps its queues and step history in `docintel_dbos`, pg_textsearch ranks keywords with BM25, pgvector holds the embeddings in the invoice row with an HNSW index, and pg_trgm finds near-miss invoice numbers and supplier names.

Model weights come read-only from the host's Hugging Face cache, and the model servers start with `HF_HUB_OFFLINE=1`. RapidOCR's weights ship inside the `ocr` image.

## Networks

Every network is `internal` except `public` and `egress`.

| Network | Members | Why |
|---|---|---|
| `public` | caddy | Lets Docker publish Caddy's port |
| `edge` | caddy, web, api | Caddy has a fixed address (`.2`); the api trusts `X-Forwarded-For` from it only |
| `data` | api, worker, migrate, db, blob | Database and blob store |
| `sandbox` | worker, parser | The parser's only network |
| `ai` | worker, ocr, embed, vllm-llm, vllm-ocr | Model servers |
| `search` | api, embed | Query embeddings for the api without joining `ai` |
| `egress` | worker | The route to the Claude API in cloud mode. `compose.private.yaml` removes it |

So only Caddy and, in cloud mode, the worker can reach outside the machine. The api is on neither `ai` nor `egress`: smart-search parsing goes through the worker.

## Pipeline

One durable workflow per file and one per document. Workflow arguments and step results carry IDs, numbers and error codes only, never document text or file names.

| # | Stage (`stage_runs.stage`) | Where | What happens | When it fails |
|---|---|---|---|---|
| 1 | upload | api | Streams each part into the blob store while computing its SHA-256, under a fresh 256-bit key. The same hash as a live file returns `duplicate_of` and the copy is deleted. Enqueues `process_file` | 413 over `MAX_FILE_MB`, 422 over 50 parts, 429 over the daily quota |
| 2 | `inspect` | worker → parser | The parser decides the type from the bytes, enforces size, page and pixel limits, and refuses encrypted PDFs, macro workbooks and zip bombs | File `rejected` with a reason code; `failed` if the fault is ours |
| 3 | `acquire` | worker → parser, ocr | Batches of 8 pages on queue `ocr`. Per page: a 300 DPI PNG and the text-layer spans. A page with little or broken text, hidden text, or a full-page image goes to OCR, as does every image file. Spans become lines `p{page}l{n}`; the PNG is stored encrypted, the lines in `pages` | That page fails; the rest of the file carries on |
| 4 | `segment` | worker (LLM for unclear pairs) | Splits PDFs and images into documents. "Page x of N" and invoice numbers decide first; only unclear page pairs go to the model. Each boundary keeps its method and confidence; doubtful ones mark the document `uncertain_split` | The file fails with the code (no documents to show) |
| 4b | `extract` (the `map` call is recorded in `extraction_runs` only) | worker (one LLM call per sheet) | Spreadsheets instead: the model maps columns from the header and a 20-row sample, then code turns every row into an invoice with cell references as evidence. A `single_invoice` sheet goes through stages 5 to 12 as one page | A refused or invalid mapping call, or a mapping that keeps no column, skips the sheet; the file does not fail and may end `completed` with no invoices (see Known limits) |
| 5 | `extract` | worker → LLM | Numbered lines plus page images, one call for a document of up to 6 pages and about 40 expected item rows; anything longer gets a header call and line-item calls on 4-page chunks. The answer and its token usage go into `extraction_runs` at once, so a retry later on never pays for it twice | Document `failed`; it still gets an empty invoice in review, so a person can type the values against the pages |
| 6 | `verify` | worker → LLM | A second, text-only read of the header fields (`SECOND_READER`: always, on_doubt, off). Own checkpointed step | Lowers confidence |
| 7 | `ground` | worker → ocr | Every value must appear on the lines it cites, or it is nulled and kept as a rejected candidate with the reason. Values on text-layer lines are then checked against the page image (the cited lines cropped and OCR'd); a value the image does not show is nulled as `not_visible` and the invoice is flagged `suspicious_content` | Value nulled, candidate kept |
| 8 | `repair` | worker → LLM | One re-ask per failing header field, at most three per document, never for line items or `not_visible` values. A repaired value is grounded again | Field stays null |
| 9 | `score` | worker | Confidence per field from grounding, reader confidence, agreement of the two reads, arithmetic and source, through `calibration.json` | |
| 10 | `persist` | worker | Writes the invoice and line items in one transaction under the duplicate-key advisory lock, and re-checks invoices sharing the old or new key. Never overwrites a field a reviewer corrected | Retried |
| 11 | `validate` | worker | The rules in [validation-and-duplicates](features/validation-and-duplicates.md) plus the pipeline's flags. No open error or warning: `auto_approved`; otherwise `needs_review`. A person's decision is left alone unless a re-extraction changed the values | Issues recorded |
| 12 | `index` | worker → embed | Search text and the embedding. An embedding outage leaves it empty; keyword search still works, and `python -m docintel.cli reindex` fills it in later | Retried |

`verify` (step 6) is its own DBOS step; steps 7 to 10 run inside one DBOS step called `analyse`, and each still records its own `stage_runs` row, which the file page shows as a timeline. Details of each stage are in the feature pages: [upload and page reading](features/upload-and-page-reading.md), [splitting](features/document-splitting.md), [spreadsheets](features/spreadsheets.md), [extraction](features/ai-extraction.md), [grounding and confidence](features/grounding-and-confidence.md), [validation](features/validation-and-duplicates.md), [search](features/search.md).

Statuses. File: `uploaded → processing → completed | completed_with_errors | failed | rejected`. Document: `pending → completed | failed`. Invoice review: `auto_approved | needs_review | approved | rejected`.

### Queues

| Queue | Limit across all workers | Runs |
|---|---|---|
| `files` | 4 | `process_file` for files up to 100 MB |
| `large_files` | 2 | `process_file` for larger files |
| `ocr` | 4 | `acquire_batch`, up to 8 pages. Each file has one batch queued at a time, so files take turns |
| `llm` | `LLM_CONCURRENCY` (2 for Claude; 8 for local, the `compose.gpu.yaml` default, measured on dev60; 4 is only the code fallback) | `prepare_documents` (splitting or the sheet path) and one `process_document` per document. Every model call also passes the worker's gate: `LLM_CONCURRENCY` calls in flight and `LLM_RPM` starts per minute |
| `query` | 1, 30 per minute | Smart-search parsing. The api stores the query in `search_requests` and enqueues only its ID |

`process_file` ends after page reading and hands the documents to `file_documents`, an unqueued workflow, so a file waiting for the LLM does not hold a `files` slot.

## Failure model

- Durable steps. Each stage is a DBOS step whose result is stored in Postgres. When the worker dies, DBOS recovery on restart resumes every pending workflow from its last finished step; a 2000-page file does not start over.
- Two kinds of error. `PermanentError(code)` is never retried (a bad file, a model refusal). `TransientError(code)` (timeouts, 429, 5xx, blob or database outages) is retried 5 times with durable backoff from 2 seconds, doubling each time. Every step lets only coded errors out (`internal_error` for anything unexpected), so a library message quoting row content never reaches the logs or the DBOS tables.
- Small blast radius. When a batch of pages fails for good, each missing page is retried alone, so one bad page fails only itself. A failed document never fails its file. The file ends `completed_with_errors`, and `failed` only when every page or every document failed.
- Stale runs stop themselves. Every write checks the file's `run_no`, so a run replaced by a reprocess stops at its next write.
- Supervision. Every 30 seconds the worker:
  - enqueues files still `uploaded` after two minutes (the api died before enqueueing; the workflow ID is fixed per run, so nothing runs twice);
  - marks files `processing` with no live workflow after two minutes as `failed` / `interrupted`, so they can be reprocessed or erased instead of hanging forever (the stuck-file sweep);
  - exits with status 3 when one of its own workflows is pending but not running in three passes in a row (`ORPHAN_PASSES`; its body died on a database error). Compose restarts it, and recovery resumes the workflow.
- Startup. The worker enqueues every file still `uploaded` and publishes its settings to `worker_settings` for `GET /config`.
- Reprocessing. `POST /files/{id}/reprocess` starts run `run_no + 1`, by default only for failed documents. Pages are not read again unless missing. `PUT /files/{id}/segments` replaces only the documents whose page range changed. Corrections survive a reprocess that re-runs a document, but a document replaced by a segment edit, or by the automatic re-split when a page is newly acquired, is deleted together with its invoice and corrections (the UI asks for a tick before it does so).
- Database or blob down. Steps fail transiently and are retried; the supervision loop skips its pass and tries again. `GET /readyz` answers 503 until both are back.

The failure scenarios are tests: `services/core/tests/failure/` runs hostile files, the reader down, LLM timeout, refusal and invalid JSON, a database restart, a worker killed in the middle of a file, and visible and hidden prompt injection against the real parser, OCR and embedding containers.

## Security boundaries

| Boundary | What enforces it |
|---|---|
| Untrusted bytes | Only `parser` opens them: no secrets, no environment file, no volumes, `sandbox` network only, each parse in a child process with memory, file-size and time limits. The browser never parses a PDF; it shows the PNGs the sandbox rendered |
| Untrusted text | The model sees document text inside an untrusted-data block, has no tools and must answer in a schema. Grounding and the visible-text check decide what is stored, not the model |
| The api | Never on `ai` or `egress`; never calls a model; deny-by-default auth before the body is read |
| Leaving the machine | Only the worker, only in cloud mode, only over `egress`. Private mode removes that network and refuses cloud providers at startup |
| Data at rest | One key per file, wrapped by the master key in `secrets/master_key`; erasing a file deletes its key. The database relies on disk encryption |
| Containers | Read-only root, `cap_drop: ALL`, `no-new-privileges`, non-root users, memory and process limits, health checks, images pinned by digest |
| Database roles | Migrations as `docintel_owner`; the services run as `docintel_app`, which cannot update or delete `audit_log` or `corrections` |

What leaves the machine in cloud mode, the private-mode proof, container exceptions and the OWASP tables with the test behind each control: [`security.md`](security.md).

## Decisions confirmed by the owner

Two calls were made during the build and later confirmed by the project owner:

- **PDFs that carry only an owner (permissions) password are accepted.** Such a file opens without any password; the owner password only restricts actions like printing or editing. The parser reads it and marks the file with the flag `permissions_encrypted`, so a reviewer can see it was protected. A PDF that needs a password to open is still rejected as `encrypted`. The spec originally said to reject every encrypted PDF; accepting permission-only files is a deliberate change, because businesses often send invoices locked against editing.
- **RapidOCR (PP-OCRv6 on CPU) is the default page reader; PaddleOCR-VL is opt-in.** On a 30-page head-to-head on this hardware, the two found the true values equally often (0.934 vs 0.941 on synthetic scans, 0.893 vs 0.892 on CORD receipts). RapidOCR never looped, kept accented characters and left the GPU memory to the extraction model; PaddleOCR-VL looped on 2 of 30 receipts. PaddleOCR-VL stays available with `OCR_ENGINE=paddleocr_vl` and the `vl-reader` compose profile, and was checked end to end on 10 scanned invoices (it read 12 of 13 pages and fell back to RapidOCR on one dense page, as designed).

## Known limits

These are known behaviours of the pipeline as evaluated. Each one fails quietly or fails safe; none was fixed before the evaluation because the fix would change segmentation, routing or the figures in it. Two routing gaps found by Fable final review A were closed after it (the first two entries below); the evaluated build predates both, and they change which documents go to review, never a stored value.

Splitting and routing:
- A credit note or payment reminder that quotes the invoice's number is joined to the invoice. The number rule joins two pages when each shows exactly one labelled number and the numbers are equal, and "Credit Note CN-7 / Re: Invoice No: INV-100" counts as showing `INV-100`. The join gets confidence 0.95. The same happens when one invoice page is scanned twice. It is the invoice that is lost, not the credit note: in Fable final review A's probe (invoice INV-100 for GBP 120.00, then credit note CN-7 for GBP 60.00), the one stored record held CN-7, its date, its 60.00 total and its single line, every confidence 0.99, and on the evaluated build it was `auto_approved` with no issue. Fixed after the evaluation, routing only: when a page after a document's first opens with a different document's title (credit note, debit note, reminder, statement; English, German, French) or refers to an invoice by number ("Re: Invoice No:", "zu Rechnung Nr."), and the first page's head does not, the document gets an `uncertain_split` issue naming those pages and goes to review. The join, the boundary, the values and the confidences are unchanged, so the record still holds the wrong document until a reviewer splits it. A reminder printed before its invoice is not caught. On the published runs' multi-page documents (text layer, offline) the check fires on none, so no published figure moves.
- Lost line items raise no issue when the line-sum check cannot run. The check is skipped when there are no rows or when any kept row has a null amount. A chunk of item rows refused or invalid, a row over 160 characters whose amount column is cut off, or a row grounding dropped whole (`item_dropped`, neither description nor amount grounded) still end this way: if the header adds up, the invoice can be `auto_approved` with missing lines. A cell nulled by grounding no longer does. On the evaluated build it raised nothing, and none of the 6 scans sent straight through in the published scan run was fully right (all 6 had refused line cells). Fixed after the evaluation, routing only: a line cell grounding refused (`<cell>:not_visible`, `<cell>:ungrounded:<reason>`) raises one `ungrounded_value` warning per invoice, field `line_items`, listing the cells; no value changes. Recomputed offline from the result files, the scan run would send 96 of 96 to review (published 90) and clean synthetic stays 64 of 96. A reviewer's correction re-validates without the line notes, so the warning closes on the first saved correction.
- A spreadsheet whose sheets map to nothing ends `completed` with zero invoices and no error code. This happens when the mapping call is refused or invalid, or when the header row lies outside the 20-row preview and every column is dropped.
- A CSV cell such as `"1,659"` is read as 1659. A comma followed by three digits is taken as a thousands mark in sheets. `12,50` still reads as 12.50 and `0,190` as 0.190. Without a line amount column to disagree with it, a wrong quantity or unit price is stored with no issue.
- Line grouping treats an overlap of exactly 0.50 of the shorter height as a different row, because the overlap must exceed half the shorter height (and be at least half the taller). Spans that overlap exactly that much, which is rare, land on separate lines.

Long documents and numbers:
- A document of more than about 17 dense pages (50 lines each) gets no second read and no repair on the local model. Both send the whole document in one call, which passes the 32k context. The overflow is treated as "not run" and nothing records it.
- Money columns are `NUMERIC(18,4)`. A unit price with five decimals is rounded on insert (0.04167 is stored as 0.0417), which can raise a false `line_amount_mismatch`, and a reviewer cannot type the printed value back because the API accepts four decimals. An amount with 15 or more integer digits fails the document as `internal_error`.

Failures and cost figures:
- An OCR outage during the visible-text check fails an extracted document after about 30 seconds of retries, and the document gets no empty invoice.
- Calls that end refused, truncated or invalid are missing from the cost figures. In cloud mode a call cut at `max_tokens` can bill up to 16,000 output tokens that never reach the stats. The repair usage of an `analyse` attempt that later fails is lost and paid again on retry.
- Throughput: `LLM_RPM` (default 50 model call starts a minute per worker) also caps the local model, because neither compose file overrides it. It does not bind at dev60 throughput (about 20 to 27 calls a minute with `LLM_CONCURRENCY` 8). It can bind on a 1000-page run of about 727 documents with two or three calls each, so read the scale timing with that ceiling in mind.

## Operations runbook

- A deploy that bumps `APP_VERSION`: files still in flight end `failed` or `interrupted` about two minutes later. Reprocess them (`POST /files/{id}/reprocess`, milestone m3).
- A local model restart fails in-flight documents once the 30 s retry budget runs out. Reprocess them (m11).
- Docker address-pool exhaustion ("all predefined address pools have been fully subnetted") when many compose projects exist: `docker network prune` to remove unused networks.
