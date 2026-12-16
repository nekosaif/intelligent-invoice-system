# core: API and worker

`services/core` is one Python package, `docintel`, built into one image (`docintel-core:dev`). The same image runs two processes:

- `api`: the FastAPI application behind Caddy (`uvicorn docintel.api.app:create_app --factory`).
- `worker`: the durable pipeline (`python -m docintel.pipeline.workflows`), built on DBOS Transact. Workflow state lives in Postgres, in a separate database called `docintel_dbos`.

The API never parses an uploaded file and never calls a language model. It stores bytes, enqueues work and serves results. The worker talks to the parser, the OCR service and the model servers over internal networks.

## Modules

| Path | What it holds |
|---|---|
| `api/` | HTTP routes: `app.py` (factory, health, error format), `auth.py`, `files.py` (streaming upload, list, detail), `invoices.py` (list, detail, corrections, approve, reject, history), `search.py`, `stats.py`, `erasure.py` (file erasure, page images), `reconcile.py` (cross-verification), `config.py` (`GET /config`) |
| `auth/` | Sessions and API keys (`sessions.py`), Argon2id passwords, the deny-by-default `AuthGate` middleware and role checks (`deps.py`), Postgres-backed rate limits, the append-only audit log |
| `ai/` | One `LLMProvider` interface with two implementations: `claude.py` (Anthropic Messages API, structured outputs) and `local.py` (vLLM's OpenAI-compatible server). `schema.py` holds every response model. `prompts/` holds the versioned prompt files |
| `pipeline/` | `workflows.py` (DBOS workflows and queues), `stages.py` (inspect, page acquisition, the stage recorder), `document.py` (segmentation, the spreadsheet path and the per-document stages, as plain functions the workflows run), `persist.py` (writing an invoice, re-validation), `visible.py` (the visible-text check), `layout.py` (spans to lines, prompt rendering), and the extraction building blocks: `segment.py`, `extract.py`, `ground.py`, `verify.py`, `confidence.py` with `calibration.json`, `sheets.py` |
| `validation/` | `rules.py` (the validation rules, duplicate detection), `arith.py` (the three arithmetic checks, shared with confidence scoring) and `review.py` (duplicate re-checks on other invoices and the review view of field metadata, shared by corrections and the pipeline) |
| `search/` | `query.py` (hybrid search: BM25, vectors, trigrams, reciprocal rank fusion), `embed.py` (search text and embeddings per invoice), `smart.py` (LLM query parsing), `requests.py` (the worker's smart-search workflow and `query` queue) |
| `reconcile/` | `match.py`: pairs two sets of invoices and lists the differences. Pure code |
| `db/` | SQLAlchemy models (`models.py`) and the async session (`session.py`). Migration `alembic/versions/0001_initial.py` is the DDL of record |
| `clients/` | HTTP clients for the parser, the OCR service and the embedding server. Each maps HTTP status to a permanent or transient error code |
| `blob.py` | The encrypted blob store on SeaweedFS (see below) |
| `cli.py` | Admin commands: `create-user`, `create-api-key`, `retention`, `migrate-dbos` (the DBOS system tables) and `reindex` (embeds invoices left without an embedding, the recovery after an embed outage) |
| `metrics.py` | `GET /metrics` in Prometheus format, computed from the database at scrape time |
| `logging.py` | JSON logs, one object per line. IDs, stage names, durations and error codes only |

## How a file flows through the pipeline

1. Upload (`POST /api/v1/files`, multipart, up to 50 files per request). Each part is streamed straight into the blob store while its SHA-256 is computed. Nothing is held whole in memory or spooled to disk. Each file gets its own random 256-bit key.
2. The API inserts a `files` row with `INSERT ... ON CONFLICT (sha256)`. If the same bytes already exist as a live file, the response carries `duplicate_of` and the new copy is deleted from storage.
3. The API enqueues workflow `file:{id}:{run_no}` on queue `files`, or on `large_files` for files over 100 MB. If the API dies before enqueueing, the worker picks up every file still marked `uploaded` when it starts.
4. Inspect. The worker streams the original from the blob store to the parser (`POST /blobs`). The parser decides the real type from the bytes, enforces the size, page and pixel limits, and rejects encrypted PDFs, macro workbooks and zip bombs. The file becomes `processing`, with its kind and page count recorded.
5. Acquire. For PDFs and images, pages are fetched in batches of eight on queue `ocr`, one page per parser request, so a worker holds one page image per batch at a time. For each page the parser returns a 300 DPI PNG and its text-layer spans (control characters become spaces). If the parser says the page needs OCR (little or no text, broken characters, hidden text, or a full-page image), or the file is an image, the PNG goes to the OCR service instead and its spans replace the text layer. Spans are grouped into visual lines with IDs such as `p3l7`. The page PNG is stored encrypted under the file's key, and the lines, boxes and quality figures go into `pages`.
6. Documents (queue `llm`, workflow `prepare_documents`). PDFs and images are split into documents (`segment`): page counters and invoice numbers decide most boundaries, and only unclear page pairs go to the LLM. Each document becomes a `documents` row. Spreadsheets take another path, described below.
7. One workflow per document, `doc:{document_id}:{run_no}` on queue `llm`:
   - `extract`: the LLM reads the numbered lines (and page images) and returns the schema. The answer and its token usage are stored in `extraction_runs` before anything else happens, so a later retry does not pay for it again.
   - `verify` (its own checkpointed step): a second, text-only read of the header fields (`SECOND_READER`: always, `on_doubt` = only when a value failed grounding or arithmetic, or off). Stored in `extraction_runs`, so a retry of a later stage never calls the model again.
   - `ground`: every value must be printed on the lines it cites, or it is nulled and kept as a rejected candidate. Then the visible-text check: the cited lines on text-layer pages are cropped from the page image, stacked into one strip and read by the OCR service; a value the image does not show is nulled with reason `not_visible` and the invoice is flagged `suspicious_content`.
   - `repair`: one re-ask per failing header field, at most three. A repaired value goes through grounding and the visible-text check again. A `not_visible` value is never re-asked.
   - `score`: per-field confidence from the signals (grounding, reader confidence, agreement, arithmetic, source).
   - `persist`: the invoice and its line items are written in one transaction under the duplicate-key lock, with the duplicate check and the re-check of other invoices sharing the old or new key. A field a reviewer corrected (`source: human`) is never overwritten, and neither are line items a reviewer edited.
   - `validate`: the rules in `docs/features/validation-and-duplicates.md` plus the flags only the pipeline knows (uncertain split, low-quality scan, suspicious content). No open error or warning means `auto_approved`, otherwise `needs_review`. A reviewer's approve or reject is left alone.
   - `index`: search text and embedding. An embedding outage leaves the embedding empty; keyword search still works, and `python -m docintel.cli reindex` fills it in later.

   A document that fails ends `failed` with its error code and never fails the file. If the extraction itself failed (for example the model refused), the document still gets an empty invoice in `needs_review`, so a reviewer can type the values in against the page images.
8. Finish. The file ends `completed`, `completed_with_errors` (some pages or documents failed), `failed` (every page or every document failed, or a fault on our side) or `rejected` (the parser refused the file, with a reason code). A file whose pages are all blank completes with no documents.

Every step writes a `stage_runs` row with its attempt number, duration and error code. The web app shows these as a timeline.

Errors are either permanent (never retried) or transient (timeouts, 429, 5xx, blob or database outages). Transient errors are retried five times with durable backoff starting at 2 seconds. When a batch of pages fails permanently, each missing page is retried alone, so one bad page fails only itself. Every write checks the file's `run_no`, so a run that has been replaced stops at its next write. Workflow arguments, step results and step errors carry IDs, numbers and error codes only. Every step lets only coded errors out (`internal_error` for anything unexpected), so a database or library message quoting row content never reaches the DBOS tables or the logs.

Supervision: every 30 seconds the worker enqueues files still `uploaded` after two minutes (a lost enqueue), marks files `processing` with no live workflow `failed` / `interrupted` (so they can be reprocessed or erased), and exits with status 3 when one of its own workflows of the current application version is pending but not running (its body died on a database error) on three passes in a row; compose restarts it and DBOS recovery resumes the workflow from its last step. Workflows of an older `APP_VERSION` are never resumed by DBOS: they count as dead, are logged once by ID, and their files are marked `failed` / `interrupted`. Smart-search parsing passes the same LLM gate as the pipeline.

Spreadsheets: for each sheet the rows are read from the parser and one LLM call maps the columns and classifies the sheet. Register and line-item sheets become invoices directly (source `sheet`, one document per invoice, evidence as cell references such as `Invoices!D3`), with no LLM reading any row. A `single_invoice` sheet becomes one page and goes through the normal per-document stages.

Reprocessing (`POST /files/{id}/reprocess`) starts a new run (`run_no` + 1). By default only failed documents run again; `{"only_failed": false}` runs every document. Pages are not fetched again unless they are missing, and documents are not split again unless a stored page belongs to none of them. Human corrections survive a re-run of a document. `PUT /files/{id}/segments` replaces the documents whose page range changed and runs only those; a replaced document is deleted with its invoice and corrections. The automatic re-split on reprocess, when a page is newly acquired, does the same.

## Queues

| Queue | Limit (across all workers) | Runs |
|---|---|---|
| `files` | 4 | `process_file` for files up to 100 MB |
| `large_files` | 2 | `process_file` for larger files |
| `ocr` | 4 | `acquire_batch`, up to 8 pages each. Each file has at most one batch queued at a time, so files share OCR capacity in turn |
| `llm` | `LLM_CONCURRENCY` workflows | `prepare_documents` (segmentation or the spreadsheet path) and `process_document`, one per document. They are awaited by `file_documents`, an unqueued workflow that `process_file` starts after acquisition, so the file's `files` slot is free while its documents wait. Every model call inside them also passes the worker's one LLM gate (`limits.py`): `LLM_CONCURRENCY` calls in flight and `LLM_RPM` call starts per minute across all workflows. OCR reads (acquisition and the visible-text check) share a gate of 4 |
| `query` | 1, 30 per minute | `parse_search_request`: smart-search query parsing. The API stores the query in `search_requests` and enqueues only the row ID. Registered by `search.requests.register()`, which `workflows.register_queues()` must call |

## Blob storage and encryption

Every stored object (the original and each page PNG) is encrypted by SeaweedFS with a customer-supplied key (SSE-C). Each file has its own 256-bit data key. The key is stored in `files.wrapped_dek`, wrapped with AES-256-GCM under the master key from `secrets/master_key`, with the file's blob prefix as associated data so a wrapped key only opens its own file. The module never logs keys or document bytes and pins the AWS SDK loggers to WARNING, because at DEBUG they print the key header.

## Roles

There are three roles, and each includes the ones below it.

| Role | Can |
|---|---|
| `viewer` | List and read files, page images, invoices and their history, reconciliations; search; read `/stats` |
| `reviewer` | Everything a viewer can, plus upload files, correct invoice values, approve and reject, run reconciliations |
| `admin` | Everything a reviewer can, plus erase files, read `/config` and `/metrics` |

Users and API keys are created from the command line inside the api container:

```bash
docker compose exec api python -m docintel.cli create-user --email you@example.com --role admin
docker compose exec api python -m docintel.cli create-api-key --email you@example.com --name eval
```

The first prompts for a password (at least 12 characters). The second prints a `dk_...` key once; only its SHA-256 is stored. A key acts with its owner's role.

Every route except login, health and readiness needs a caller. The `AuthGate` middleware checks this before routing and before the body is read, so an anonymous request never gets an upload parsed. Browser sessions use the `__Host-session` cookie (HttpOnly, Secure, SameSite=Strict, 12 hours, never extended), and unsafe methods with a cookie must carry the app's own `Origin`. Logins are limited to 5 failures per minute per address and email pair. Rate-limit keys and failed-login audit rows hold an HMAC of the email and address, never the values.

## Endpoints

All under `/api/v1` except `/metrics`. Errors are `{"code": ..., "detail"?: ...}`. The OpenAPI document is at `/api/v1/openapi.json` for signed-in callers (`make gen-api` builds it from the code); no interactive docs are served.

| Method and path | Minimum role | Notes |
|---|---|---|
| `GET /healthz`, `GET /readyz` | none | `readyz` checks the database (reachable and migrated) and blob store, 503 if either is not ready |
| `POST /auth/login`, `POST /auth/logout`, `GET /auth/me` | none / any | Login body is capped at 4 KiB |
| `GET /auth/demo`, `POST /auth/demo` | none | The open demo (`DEMO_VIEWER_EMAIL`): 204 or 404; a viewer session, or 404 when off |
| `POST /files` | reviewer | Multipart field `files`. 413 over `MAX_FILE_MB`, 422 for more than 50 parts |
| `GET /files`, `GET /files/{id}` | viewer | Detail includes stage runs (`?all_runs=true` for every run) and documents. Every file carries `invoice_counts` (total, needs_review, approved, rejected) and `documents_failed` |
| `POST /files/{id}/reprocess` | reviewer | Body `{only_failed?}` (default true). 202 with the file detail; 409 `busy` while the file is uploaded or processing |
| `PUT /files/{id}/segments` | reviewer | Body `{segments: [[from, to], ...]}`: ordered, non-overlapping, covering every non-blank page. 422 `invalid_segments` otherwise; 409 `busy` while processing |
| `GET /invoices`, `GET /invoices/{id}`, `GET /invoices/{id}/history` | viewer | Money travels as decimal strings. The list is newest first; in review-queue order (needs review first, then oldest) with `needs_review=true` or `sort=queue`; in document order with `file_id`. It filters by `issue_code` and carries each `version`. History adds `decisions` (approve, reject, correct, with reasons). Views are audited, at most once per user and invoice per 10 minutes |
| `PATCH /invoices/{id}` | reviewer | Needs `If-Match: <version>`; 428 without it, 409 on a stale version. `confirm: [field]` accepts values as read |
| `POST /invoices/{id}/approve`, `POST /invoices/{id}/reject` | reviewer | Need `If-Match`; optional body `{reason}` (500 characters at most). Approve returns 409 `open_errors` while an error-level issue is open |
| `GET /search` | viewer | `mode` = hybrid, keyword, semantic or smart |
| `GET /stats` | viewer | Straight-through rate, corrections per field, stage latency, cost per document and in total, invoice count, review backlog (count and oldest), failures by error code |
| `GET /files/{id}/pages/{n}/image` | viewer | The stored page PNG, decrypted; `Cache-Control: private, no-store`; 404 if missing |
| `DELETE /files/{id}` | admin | Erases the file and everything derived from it (`docs/features/security-and-privacy.md`). 204; 409 `busy` while processing; 404 if unknown or already erased |
| `POST /reconciliations` | reviewer | Body `{left_file_id, right_file_id}`; both files `completed` or `completed_with_errors`, else 409 `not_completed`. 201 with the stored snapshot |
| `GET /reconciliations`, `GET /reconciliations/{id}` | viewer | List newest first (summaries), or one snapshot with its items |
| `GET /config` | admin | The worker's non-secret pipeline settings (contracts §5), recorded by `eval/run.py`. The worker publishes them to the one-row `worker_settings` table at startup (`docintel.runtime`); the API's own settings stand in until a worker has run. Adds `build_id` (a hash of the installed package, or `$BUILD_ID`) and `worker_settings_updated_at`; `ocr_engine` is read from the OCR service's `/healthz` |
| `GET /files/lookup?sha256=` | admin | Preflight: `{exists, file_id, status, owner_is_caller}` for a content hash (60 per minute); no name or content |
| `GET /metrics` | admin | Prometheus text. Caddy does not forward it, so it is reachable on the internal network only |

## Configuration

Values come from the environment (`.env` at the repository root, see `.env.example`). Secrets come from files in `/run/secrets`, which compose mounts from `secrets/`. `DATABASE_URL` is read from the secret file of that name.

| Setting | Default | Meaning |
|---|---|---|
| `LLM_PROVIDER` | `claude` | `claude` or `local` |
| `PRIVATE_MODE` | `false` | When true, `LLM_PROVIDER` must be `local`; settings refuse to load otherwise |
| `LLM_MODEL_EXTRACT`, `LLM_MODEL_VERIFY`, `LLM_MODEL_SEGMENT`, `LLM_MODEL_MAP`, `LLM_MODEL_QUERY` | empty | Model per stage. Empty means the provider default: `claude-opus-5-5` or `Qwen/Qwen3.5-9B` |
| `LLM_EFFORT` | `medium` | Claude effort level: low, medium, high, xhigh, max |
| `LLM_RPM` | `50` | Model call starts per minute, per worker process (the LLM gate). It also caps the local model: about 50 calls a minute in total, not binding at dev60 throughput (20 to 27 calls a minute) but possibly binding on a 1000-page run |
| `LLM_CONCURRENCY` | `2` for Claude; `compose.gpu.yaml` sets `8` for local (the code fallback is `4`) | Calls in flight on the `llm` queue and inside one document. Set it once in `.env`: api and worker read the same value |
| `LOCAL_LLM_BASE_URL` | `http://vllm-llm:8000` | The local vLLM server |
| `LOCAL_LLM_API_KEY_FILE` | unset | Key file for a hosted OpenAI-compatible server, sent as `Authorization: Bearer`. Unset: no header (the local vLLM needs none) |
| `OCR_ENGINE` | `rapidocr` | `rapidocr` or `paddleocr_vl`. The OCR container reads the same variable; core only reports it |
| `EXTRACT_SEND_IMAGES` | `always` | Which page images go to the extractor: always, ocr_pages or never. With `LLM_PROVIDER=local` the default becomes `ocr_pages`; an explicit value wins |
| `EXTRACT_SINGLE_CALL_PAGES` | `6` | Documents up to this many pages are extracted in one call |
| `SECOND_READER` | `always` | `always`, `on_doubt` (only when a value failed grounding or arithmetic) or `off` |
| `REVIEW_THRESHOLD` | `0.85` | Field confidence below this raises a `low_confidence` issue |
| `UPLOAD_DAILY_LIMIT` | `2000` | Files one user may upload per day; over it, 429 `rate_limited` |
| `MAX_FILE_MB` | `500` | Upload size cap per file. Compose passes the same variable to the parser |
| `MAX_PDF_PAGES`, `MAX_IMAGE_MP` | `2000`, `100` | Not read by core. Compose passes the same variables to the parser, which enforces them |
| `RETENTION_DAYS` | unset | Read by `docintel.cli retention`: files uploaded more than this many days ago are erased. Unset means keep forever; zero or negative refuses to start |
| `GROUNDING_MODE` | `on` | `off` is the no-grounding evaluation ablation: grounding is recorded (status, rejected candidate, note `grounding_off`) but values are kept, and repair and the visible-text check are skipped. API and worker refuse to start with it unless `EVAL_MODE=true` |
| `ANTHROPIC_INFERENCE_GEO` | unset | Passed to Claude as `inference_geo` when set |
| `EVAL_MODE` | `false` | Allows `GROUNDING_MODE=off`. Nothing else reads it |
| `DATABASE_URL` | `postgresql+psycopg://docintel_app@db:5432/docintel` | Runtime role connection. The worker derives the DBOS database URL from it |
| `S3_ENDPOINT`, `S3_BUCKET` | `http://blob:8333`, `docintel` | SeaweedFS S3 gateway and bucket |
| `PARSER_URL`, `OCR_URL`, `EMBED_URL` | `http://parser:8000`, `http://ocr:8000`, `http://embed:80` | Internal services |
| `PUBLIC_ORIGIN` | `https://localhost:8443` | The `Origin` accepted on cookie-authenticated writes and on login. Several may be given comma-separated (the hosted demo accepts its public host and its local site). Scheme, host and port only: a sub-path does not belong here |
| `DEMO_VIEWER_EMAIL` | empty (off) | The open demo: `POST /api/v1/auth/demo` (same `Origin` check as login, 30 a minute per client address) signs anyone in as this user with no password, and `GET` on it answers 204, or 404 when off. The user must exist, be enabled and have the role `viewer`, else 403. Password login is refused for it, so nobody can lock it out with wrong guesses. The hosted demo sets it |
| `MASTER_KEY_FILE` | `/run/secrets/master_key` | Base64 of 32 bytes; wraps every per-file key |
| `ANTHROPIC_API_KEY_FILE` | `/run/secrets/anthropic_api_key` | Claude API key. Compose mounts it on the worker only (an empty file unless `LLM_PROVIDER=claude`) |
| `S3_ACCESS_KEY_FILE`, `S3_SECRET_KEY_FILE` | `/run/secrets/s3_access_key`, `/run/secrets/s3_secret_key` | Blob store credentials |
| `SESSION_SECRET_FILE` | `/run/secrets/session_secret` | HMAC key for rate-limit keys and failed-login audit rows. At least 32 bytes, or the API refuses to start |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW` | `10`, `10` | Async connection pool per process |
| `FORWARDED_ALLOW_IPS` | `10.231.10.2` | Peers whose `X-Forwarded-For` is trusted: Caddy's fixed address |

### Using a hosted OpenAI-compatible model

The local provider talks to any OpenAI-compatible `chat/completions` server, not only the bundled vLLM. Point `LOCAL_LLM_BASE_URL` at the server's origin (the provider appends `/v1/chat/completions`, so leave `/v1` off), set the five `LLM_MODEL_*` to the server's model name, and put the API key in a file under `secrets/` mounted on the worker as a compose secret, with `LOCAL_LLM_API_KEY_FILE=/run/secrets/<name>`. The key is read once when the provider is built and goes only into the request header; it is never logged. The worker runs as uid 10001, so the key file must be readable by that user inside the container (with rootless Docker a mode-600 file is readable only by container root). The worker needs the `egress` network (the default compose file gives it; `compose.private.yaml` takes it away). Use the base compose file without `compose.gpu.yaml`: no local `vllm-llm` is needed.

The server must accept `response_format: {"type": "json_schema", ...}` with `strict` (vLLM does), `chat_template_kwargs.enable_thinking`, and images as data URIs. The provider keeps its Qwen3.5 limits whatever the server offers: a 32,768-token context budget, at most 4 images per call, and a 300 s read timeout. A proxy in front of the server may cut long calls sooner (often about 100 s), which shows as `llm_unavailable` and is retried.

### Serving under a sub-path

The hosted demo (root README, "Hosted demo") serves the app at `https://projects.nekosaif.com/intelligent-invoice-system`. The api itself does not know about the prefix: Caddy strips `/intelligent-invoice-system` before `/api/v1/...` reaches it, and the api emits no absolute URLs. Only two settings matter. `PUBLIC_ORIGIN` lists the public origin (no path). The session cookie keeps `Path=/`, because the `__Host-` prefix requires it: the cookie is therefore sent to every path on `projects.nekosaif.com`, not just this app's. It is `HttpOnly`, `Secure` and `SameSite=Strict`, so other apps on that host cannot read it from a page, but any server-side app on the same host would receive it; host only apps you trust there, or give the demo its own hostname.

## Retention

`python -m docintel.cli retention` erases files older than `RETENTION_DAYS` (when set), deletes the stored objects of every erased file (retrying any delete that failed at erasure time), and purges smart-search requests older than an hour and expired rate-limit windows. It is idempotent, prints counts only, and exits 1 if a blob delete failed. Run it daily, for example from the host's crontab:

```cron
# m h dom mon dow   (from the repository root)
30 3 * * *  cd /srv/invoice-system && docker compose exec -T api python -m docintel.cli retention >> /var/log/docintel-retention.log 2>&1
```

## Database

Migration `0001_initial` creates every table: users, sessions, API keys, files, pages, documents, extraction runs, invoices, line items, validation issues, corrections, stage runs, reconciliations and their items, the audit log, search requests and rate counters. Migration `0002` adds the one-row `worker_settings` table (the worker's settings for `GET /config`) and lets `files.sha256` be NULL, which erasure sets. Migration `0003` makes `extraction_runs.document_id` nullable, for runs that belong to no document (smart-search parses). Invoices carry a BM25 index on `search_text`, an HNSW index on a 1024-dimension `halfvec` embedding and trigram indexes on the normalized supplier and invoice number.

Migrations run as `docintel_owner`. The services run as `docintel_app`, which cannot update or delete `audit_log` or `corrections`. The one way to delete corrections is the `erase_corrections` function, and only for invoices already deleted.

```bash
make migrate   # alembic upgrade head, then `python -m docintel.cli migrate-dbos` for docintel_dbos (make up runs it too)
```

## Tests

```bash
cd services/core && env -u PYTHONPATH uv run pytest tests/unit    # no services needed

# from the repository root
make up-test       # db and blob in compose project docintel-test
cd services/core && env -u PYTHONPATH uv run pytest -m "not gpu and not live"

# from the repository root
make lint          # ruff check, ruff format --check, mypy --strict
```

The integration tests connect to the test project on `127.0.0.1:55432` (Postgres) and `127.0.0.1:58333` (S3), migrate it and drop every table, so they never touch the dev stack. `make test` at the root does all of this plus the web checks. Markers: `integration` needs `make up-test`, `gpu` needs the model servers, `live` calls a paid API. The pipeline tests use in-process fakes for the parser, OCR and LLM (`tests/fakes.py`).

### Testing the cloud path without the API

`scripts/anthropic_stub.py` is a test tool, not part of the product. It is a small Anthropic-compatible server that takes `POST /v1/messages` exactly as the anthropic SDK sends it and forwards it upstream. With `STUB_UPSTREAM=openrouter`, the request goes to OpenRouter's Messages endpoint almost unchanged: the stub drops `fallbacks` and `inference_geo` and swaps the model for `STUB_MODEL`, and the key is read from `STUB_KEY_FILE`. With `STUB_UPSTREAM=openai` (the default), the stub translates to any OpenAI-compatible `chat/completions` server, local vLLM by default. In that mode it sends what `ai/local.py` sends: text and images as data URIs, the schema with `$defs`/`$ref` inlined (`inline_refs`), `strict`, thinking off, and temperature 0. The worker reaches the stub through the SDK's own `ANTHROPIC_BASE_URL` env var and a dummy `ANTHROPIC_API_KEY`. No code change is needed and the Claude provider stays as is. Run the worker with `LLM_PROVIDER=claude` in a separate compose project; the stub runs in the `docintel-core` image. For OpenRouter it goes on `egress` and needs the key. For local vLLM it goes on the project's internal `ai` network with no key. Against the dev stack's `vllm-llm`, attach only the stub with `docker network connect docintel_ai <stub>`, and disconnect it afterwards.

- **Fault injection.** From inside the network, `POST /_fault {"mode": "401"}` makes every call return an Anthropic-shaped 401, and the document fails `llm_auth`. `{"mode": "refusal_once"}` makes the next call return `stop_reason: "refusal"`; if that call is the extract call, the document fails `llm_refused`. `{"mode": "none"}` returns to normal. `GET /_status` shows the fault mode and the count of upstream calls.
- **Call cap.** `STUB_MAX_UPSTREAM` caps forwarded calls, because free tiers count requests.
- **Cost figure.** The reply's `model` echoes the requested Claude id, so the provider's price table applies and the recorded cost is notional Claude pricing. The real upstream model is in the stub log and in the `x-stub-upstream-model` header.
- **Local-vLLM mode tested.** Six synthetic dev invoices, four PDFs and two scans, completed through the stub against Qwen3.5-9B. Every pipeline schema (extract, verify, segment, map, query and the repair fields) was accepted and validated. vLLM 0.35's xgrammar would also accept `$defs`; the stub flattens anyway, to match `ai/local.py`. Input plus the SDK's `max_tokens` (16000) must fit vLLM's `--max-model-len`.
- **Translation check.** `docker run --rm -v "$PWD/scripts:/s:ro" --entrypoint python docintel-core:dev /s/test_anthropic_stub.py` covers message translation and every pipeline schema reaching the upstream flat.

A run through the stub exercises the cloud code path against a remote model: SDK request shape, structured outputs, usage and cost recording, and error mapping. Claude's own accuracy stays unevaluated.
