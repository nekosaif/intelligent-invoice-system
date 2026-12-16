# docintel: invoice document intelligence

docintel reads financial documents (invoices, receipts, scanned PDFs of up to 2000 pages, photos, Excel and CSV files) and turns them into structured invoice records: document type, number, date, supplier, customer, subtotal, tax, total, currency and line items. It is built for a team that receives documents in bulk and today retypes and cross-checks them by hand. People upload files, the system reads them, and a reviewer checks anything doubtful against the page before approving it.

A language model reads the documents, but the system does not trust it. Every extracted value must cite the printed lines it came from, and code checks that the value really is on those lines. A value it cannot trace is stored as empty and set aside with the reason, never guessed. Amounts are checked against each other, duplicates are detected, and each field's confidence comes from checks done in code rather than from the model's opinion of itself. The model is Claude in the cloud or Qwen on your own GPU, and every uploaded file is opened in a sandbox with no secrets and no network.

**Walkthrough video:** [`docs/walkthrough/walkthrough.mp4`](docs/walkthrough/walkthrough.mp4), a recording of the working application on the development stack with the local model, following [`docs/walkthrough-script.md`](docs/walkthrough-script.md) with on-screen captions instead of narration.

## How it was built

The whole system (design, code, tests and evaluation) was built with an AI coding assistant (Claude Code) directed by an engineer: research agents chose the models, one agent implemented each planned task and a different agent reviewed it, milestone reviews ran at each phase boundary, and every number in the evaluation was traced back to its result file. [ai-prompts.md](ai-prompts.md) shows the prompts behind that process, the questions the assistant should ask, and what is worth checking by hand. The design spec, the cross-task contracts and the task-by-task plan are in [docs/design/](docs/design/).

## What it does

1. Upload up to 50 files at a time in the browser or through `POST /api/v1/files`. The same bytes uploaded twice point at the first copy.
2. The sandbox decides each file's real type from its bytes and refuses encrypted PDFs, macro workbooks, zip bombs and oversized files, each with a reason you can read in the file list.
3. Pages are rendered at 300 DPI. A trustworthy text layer is used as is; otherwise the page is read by OCR. Every printed line gets an ID such as `p3l7`.
4. A long PDF is split into one document per invoice. Page counters and invoice numbers decide most boundaries, and the model is asked only about unclear page pairs.
5. The model extracts each document from the numbered lines and the page images. A second, text-only read checks the header fields, code grounds every value on its cited lines, and failing fields are re-asked once.
6. Validation rules check the arithmetic, missing fields, dates and duplicates. An invoice with no open warning or error is approved automatically; the rest wait in the review queue.
7. Reviewers see the page next to the values with the evidence outlined, correct what is wrong, confirm what is right, and approve or reject.
8. Search finds invoices by number, supplier, words on the page or meaning, and smart mode turns a sentence into filters. Reconciliation lines up the invoices of two files, for example a batch of PDFs against an accounting register, and shows where they differ.

Spreadsheets take a shorter path: the model sees only the header and a 20-row sample once per sheet to say which column holds what, and code converts every row. No model ever reads a row value.

Each step has its own page under [`docs/features/`](docs/features/).

## Quick start

You need Docker with Compose v2 and [uv](https://docs.astral.sh/uv/) (`make models`, `make demo` and the evaluation use it; Node 24 and pnpm only for the web tests), about 23 GB of memory for the containers (the sum of the per-service limits in `compose.yaml`; the parser alone may use 9 GB) and disk for the model weights. The model servers run offline, so their weights must be in your Hugging Face cache first (`~/.cache/huggingface/hub`, or export `HF_HUB_CACHE_HOST=<absolute path>` in your shell: `make` does not read `.env`, so a path set only there makes `make models` download to the default cache while the containers mount the other one).

```bash
make models        # once: Qwen3.5-9B and Qwen3-Embedding-0.6B at their pinned revisions (~20 GB); VL=1 adds PaddleOCR-VL
```

The CPU mode needs only the embedding model (about 1.2 GB). To fetch just that one:

```bash
uvx --from huggingface_hub==1.27.0 hf download Qwen/Qwen3-Embedding-0.6B \
  --revision 97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3 --cache-dir ~/.cache/huggingface/hub
```

Then pick one of three modes. Start with the GPU mode if you have the GPU: it is the one this submission ran and measured. Each target creates the secrets in `./secrets`, builds the images, starts the database and blob store, creates the bucket, runs the migrations and starts the rest, so it works on empty volumes.

| Mode | Command | What runs where |
|---|---|---|
| GPU, local model (the evaluated mode) | `make up-gpu` | Every number in the published evaluation comes from this mode (the later DGX Spark runs used the same local provider with the model served from DGX Spark (GB10)). Adds `vllm-llm`: Qwen3.5-9B in FP8 with a 32k context on one NVIDIA GPU with 24 GB. vLLM takes `LLM_GPU_UTIL` (default 0.85) of the whole GPU's memory, so on a larger or shared GPU set it in `.env` to what is free (0.22 is enough on a 96 GB card). `LLM_PROVIDER` defaults to `local`. Optional VL page reader: add `--profile vl-reader` and `OCR_ENGINE=paddleocr_vl LLM_GPU_UTIL=0.62 LLM_CONCURRENCY=2` (see `compose.gpu.yaml`) |
| Private | `make up-private` | The GPU mode with nothing leaving the machine: the worker loses its only route out, and api and worker refuse to start with any provider but the local one. `scripts/check_private_mode.sh` proves both on a fresh stack ([`docs/security.md`](docs/security.md#private-mode)) |
| CPU, cloud model (implemented, not evaluated in this submission) | `make secrets`, paste your Anthropic API key into `secrets/anthropic_api_key` (never into `.env`), then `make up` | Requires the `anthropic_api_key` secret; without it extraction fails and the file page shows "Cloud model not configured: set the anthropic_api_key secret or use local mode." Not run against the live Claude API for this submission. In the test suite the Claude path runs against a fake client. One manual end-to-end run used an Anthropic-compatible stub that forwarded to a free, non-Claude OpenRouter model (`scripts/anthropic_stub.py`, see `services/core/README.md`). That run exercised the code path only; Claude's own accuracy is unevaluated, and the run is not part of `make test-report`. Everything on CPU: RapidOCR for scans, embeddings on CPU. Extraction calls Claude Opus 5.5 (`LLM_PROVIDER=claude`, the default for `make up`), which costs money per document |

For a GPU or private stack, stop it with the same compose files, or `vllm-llm` keeps running: `make down COMPOSE="docker compose -f compose.yaml -f compose.gpu.yaml"` (add `-f compose.private.yaml` for private mode).

### The first user

```bash
docker compose exec api python -m docintel.cli create-user --email you@example.com --role admin
```

It asks for a password (at least 12 characters). Roles are `viewer` (read and search), `reviewer` (also upload, correct, approve, reject, reconcile) and `admin` (also erase files and read `/config` and `/metrics`). For a script, `docker compose exec api python -m docintel.cli create-api-key --email you@example.com --name script` prints a `dk_...` key once.

Open https://localhost:8443 and sign in. (A stack given another `EDGE_PORT` in `.env` serves on that port instead; then also export `EVAL_BASE_URL=https://localhost:<port>` for `make demo` and the evaluation, and `BASE_URL` for `make e2e-stack`.) Caddy issues its own certificate from a local authority that is new on every Caddy restart, so the browser warns about it. `make down` stops the stack; data stays in the `dbdata` and `blobdata` volumes. Copy `.env.example` to `.env` to change settings (models per stage, review threshold, second reader, limits; the full list is in [`services/core/README.md`](services/core/README.md#configuration)). If your Docker host supports CPU quotas, add `-f compose.cpu-limits.yaml` to cap CPU per service.

### A demo set

`make demo` creates an admin `demo@docintel.local` with a generated password in `secrets/demo-password`, then uploads a mixed set: a digital invoice with one field left off the page, a scanned receipt, a PDF holding three invoices, a password-protected PDF and a register CSV of those three invoices with one total changed. `make demo-clean` erases them again. In cloud mode Claude extracts its documents, and those calls are billed. [`docs/walkthrough-script.md`](docs/walkthrough-script.md) walks through the result.

### Hosted demo

A read-only copy runs at **https://projects.nekosaif.com/intelligent-invoice-system**, preloaded with the demo set above. It is open to anyone, with no password: a visitor lands straight in the file list as `demo-viewer@docintel.local`, a `viewer` (`DEMO_VIEWER_EMAIL` in `compose.public.yaml`, see [`services/core/README.md`](services/core/README.md#configuration)). You can open files, read invoices against their pages, search, open saved comparisons and see operations, but not upload, edit, approve, reject or start a reconciliation (the API answers 403). A "Read-only demo" note at the top of each page links to the real sign-in form, which the owner's admin account still uses. That viewer has no password login while the demo is on. Extraction there uses the owner's hosted Qwen4-35B-A3B through the `local` provider (an OpenAI-compatible server with a key), so its results are not the evaluated configuration below.

How it is run: `compose.public.yaml` is the CPU stack as compose project `iis` with its own image tags, subnets and ports, so it sits beside a dev stack. Caddy serves it in plain HTTP on `127.0.0.1:8580` for a Cloudflare tunnel on the same host (Cloudflare terminates TLS), under the sub-path, and also on `https://localhost:8544/intelligent-invoice-system` (the same app, for `make demo-public` and local checks). Put the model key in `secrets/qwen4_api_key` and its base URL in `secrets/qwen4_base_url`, then:

```bash
make up-public       # secrets, build (web with NEXT_PUBLIC_BASE_PATH=/intelligent-invoice-system), db, bucket, migrate, start
make demo-public     # the demo viewer and make demo as the admin (password in secrets/demo-password)
make down-public
```

Any other command on that stack needs the same settings, `IIS_LLM_BASE_URL=$(cat secrets/qwen4_base_url) EDGE_PORT=8544 EDGE_NET_PREFIX=10.231.20 docker compose -p iis -f compose.yaml -f compose.public.yaml ...` (`PUBLIC_COMPOSE` in the Makefile). A bare `docker compose` here acts on the project `docintel`. Sub-path settings: [`web/README.md`](web/README.md#serving-under-a-sub-path) and [`services/core/README.md`](services/core/README.md#serving-under-a-sub-path).

## Architecture

```mermaid
flowchart LR
  U[Browser] --> C[Caddy: TLS, security headers]
  C --> WEB[web: Next.js]
  C --> API[api: FastAPI]
  API --> PG[(PostgreSQL 18<br/>rows, job queue, BM25, vectors, workflow state)]
  API --> S3[(SeaweedFS S3<br/>one key per file)]
  API --> EMB[embed: TEI, Qwen3-Embedding-0.6B, CPU]
  WK[worker: DBOS workflows] --> PG
  WK --> S3
  WK --> PAR[parser: sandbox, no secrets, no network]
  WK --> OCR[ocr: RapidOCR PP-OCRv6, CPU]
  WK --> EMB
  OCR -.->|opt-in, vl-reader profile| VO[vllm-ocr: PaddleOCR-VL-1.8]
  WK --> LLM{LLM provider}
  LLM -->|local, private mode| VL[vllm-llm: Qwen3.5-9B]
  LLM -->|cloud| CL[Claude API: Opus 5.5]
```

The API never opens an uploaded file and never calls a language model. It stores bytes, enqueues work and serves results; the worker does the rest. Networks, the pipeline stage by stage and what happens when something fails: [`docs/architecture.md`](docs/architecture.md). Tables: [`docs/schema.md`](docs/schema.md).

## The stack, and why

| Layer | Choice | Why | Considered instead |
|---|---|---|---|
| Job queue and background work | DBOS Transact, with its queues and state in Postgres | Durable workflows in the database we already run. A worker killed in the middle of a 1000-page PDF resumes at its last finished step. No broker to run | The brief suggested Redis with BullMQ. Redis 8 is AGPL and a plain queue keeps no step history; Celery has the same problem, Temporal is heavy, Hatchet adds a service |
| Vectors and keyword search | pgvector (HNSW on `halfvec(1024)`), pg_textsearch (BM25) and pg_trgm, all in Postgres | Filters, BM25, vectors and fuzzy invoice numbers in one query and one transaction. A vector is deleted with its invoice. A million vectors a year is well inside pgvector's range | The brief suggested a vector database. Qdrant or Milvus would be one more service to secure and keep in sync; pg_search and VectorChord are AGPL |
| Database | PostgreSQL 18 | One store for rows, queue, search and workflow state | |
| File storage | SeaweedFS S3, every object encrypted with its own key (SSE-C) | Deleting a file's wrapped key makes every copy of it unreadable, backups included | MinIO community edition (archived in 2026), Garage (AGPL) |
| API | FastAPI, Pydantic 2, SQLAlchemy 2, psycopg 3, Alembic | Typed, and the same language as the AI code | NestJS would split the stack in two languages |
| Frontend | Next.js (App Router), TypeScript strict, Tailwind, TanStack Query | Named in the brief | pdf.js in the browser: pages are shown as PNGs the sandbox rendered instead |
| Page reader | RapidOCR with PP-OCRv6 on CPU by default; PaddleOCR-VL-1.8 on the GPU as an option | On a 30-image probe (spec §4) the CPU reader tied the GPU one, kept accents and never looped, and it leaves the GPU to the LLM | Tesseract |
| Digital PDF text | pypdfium2 | Character boxes; one parser to sandbox | PyMuPDF (AGPL) |
| Spreadsheets | python-calamine, stdlib `csv` with charset-normalizer | One reader for XLSX and XLS that never runs macros | openpyxl plus xlrd |
| LLM | Claude Opus 5.5 (cloud) or Qwen3.5-9B on vLLM (local), behind one interface | Same prompts, schema and checks in both modes. Reasons in the [design spec, §4](docs/design/design-spec.md#4-technology-choices) | |
| Embeddings | Qwen3-Embedding-0.6B on Hugging Face TEI, CPU in every mode | One model everywhere, so vectors stay comparable | jina v5, NV-Embed (non-commercial licences) |
| Edge | Caddy | TLS, security headers, one origin for the session cookie, large uploads | Next.js rewrites as the upload proxy |

Postgres replacing both Redis and a vector database is the main departure from the brief: it removes two services and one licence problem. The design and the reasons for every choice are in the [design spec](docs/design/design-spec.md) (§3 and §4); pinned versions and licences are in [`docs/stack-verification.md`](docs/stack-verification.md).

## Limits and caveats

Known pipeline limits (a credit note joined to the invoice it quotes is now flagged for review but not split; whole line rows dropped without a warning; unmapped sheets; comma decimals in CSV; long documents on the local model; cost-figure gaps; the `LLM_RPM` ceiling) are listed in [Known limits](docs/architecture.md#known-limits).

From spec §17, checked against the code as it is now:

- Discounts, shipping and withholding are not separate fields. Such invoices get a `totals_mismatch` warning and go to review with their values intact.
- A bare `$` cannot tell USD from CAD or AUD. The currency is marked inferred and reviewed.
- Day and month order is ambiguous for some dates. They are flagged `ambiguous_date`, not guessed silently.
- The default reader runs on CPU. The spec's probe measured about 28 pages a minute at best on the development machine, so a 2000-page scan takes over an hour. The opt-in GPU reader was not faster in that measurement.
- Local extraction is not bit-for-bit reproducible: vLLM output at temperature 0 can change with batching.
- The reader comparison used 30 CORD test images, which are also evaluation data. Later tuning uses the CORD validation split.
- Handwriting quality of the chosen reader is unverified.
- Tables in digital PDFs rely on preserved column spacing. Column confusion did show up; the fix shipped renders the spans as ` | ` separated columns (`pipeline/layout.py`).
- Reconciliation pairs greedily and can mis-pair near-identical invoices; optimal assignment is the upgrade.
- Workflow recovery after a worker dies depends on that worker restarting with the same executor identity. Compose guarantees this; on Kubernetes use DBOS Conductor, and several worker replicas need distinct `DBOS__VMID` values.
- Rate limiting and polling are sized for one company's team, not the public internet.
- Confidence coefficients are hand-set (`pipeline/calibration.json` says `"fitted": false`) until `make calibrate` has run.
- Synthetic invoices are cleaner than real ones; synthetic scores are an upper bound.
- Cloud cost is the spec's estimate until measured: roughly $0.08 to $0.12 per invoice on Opus 5.5 with a second read. Cheaper models, the Batch API, prompt caching or local mode lower it.

Also true today:

- One company, local accounts, three roles. No tenant isolation and no single sign-on.
- In cloud mode the worker can reach any host on the internet, not only the Claude API. Use private mode or an egress firewall where that matters.
- Known security gaps and deployment notes: [`docs/security.md`](docs/security.md#known-gaps-and-deployment-notes). Tests that document a known defect as a strict expected failure are listed in [`docs/test-results/SUMMARY.md`](docs/test-results/SUMMARY.md).
- The Claude path is covered by tests against a fake client; tests that call the paid API carry the `live` marker and are left out of `make test`.

## Tests

```bash
make test          # test db and blob (project docintel-test), the web checks, then core unit and integration tests (the failure scenarios are skipped here, see below)
make lint          # core: ruff check, ruff format --check, mypy --strict
make test-parser   # parser suite, no Docker needed
make test-ocr      # OCR suite without GPU tests
make test-web      # vitest, tsc, eslint, next build
make e2e           # Playwright against the in-browser mock API
make e2e-stack     # Playwright against the running stack, including the full review flow (needs make synth and make eval-user first)
make test-report   # every suite with JUnit XML and coverage, summarised in docs/test-results/SUMMARY.md
make scan          # Trivy on every image built here; fails on an unlisted CRITICAL finding
make sbom          # SPDX SBOM per built image, in sbom/
scripts/check_private_mode.sh   # private mode on a fresh stack of its own
```

The integration tests use their own compose project on ports 55432 and 58333 and drop every table, so they never touch your dev data; `make down-test` removes it. The failure scenarios in `services/core/tests/failure/` (hostile files, reader down, LLM timeout, refusal and invalid JSON, database restart, worker killed mid-file, prompt injection visible and hidden) run against the real parser, OCR and embedding containers with a fake LLM. They skip silently when `DOCINTEL_TEST_PARSER_URL` and `DOCINTEL_TEST_OCR_URL` are unset, so `make test` does not run them; `make test-report` starts those services and does. Each service README explains its own tests.

## Evaluation

The harness in [`eval/`](eval/README.md) drives the running system through its public API: it generates synthetic invoices whose values are known exactly, downloads CORD v2 and SROIE, uploads them, scores what comes back and renders a report. The report's tables are rendered from the result files; its summary and the table below were copied by hand from them.

```bash
make synth                 # 300 synthetic invoices in data/synth (18 templates: 12 dev, 6 held out for test)
make eval-ca eval-user     # once per stack: trust Caddy's CA, create the eval admin
make eval                  # synthetic clean and scanned, CORD, SROIE, multi-invoice streams, register reconciliation
make report                # docs/evaluation/REPORT.md from eval/results/*.json
make eval-ablate ABL=no_grounding   # one ablation: restarts only the worker with the switch, runs, restores it
                                    # (uses the compose files the running worker was started with; GPU=1 if none can be detected)
```

`--provider claude` spends money and refuses to run without `EVAL_ALLOW_PAID=1`; check the `--dry-run` estimate first.

### Results (held-out test sets, local model, frozen pipeline)

Full tables, method and diagnosis: [docs/evaluation/REPORT.md](docs/evaluation/REPORT.md). Intervals are 95% bootstrap intervals over documents. Synthetic and real data are never pooled.

| Dataset | Documents | Finished / failed | Field F1 range | All fields correct | Line-item F1 | Hallucinated fields |
|---|---|---|---|---|---|---|
| Synthetic invoices, clean PDFs | 96 | 96 / 0 | 0.851 to 1.000 | 0.396 [0.302, 0.490] | 0.940 | 3 of 11 |
| Same invoices, scanned | 96 | 96 / 0 | 0.835 to 0.968 | 0.010 [0.000, 0.031] | 0.377 | 4 of 11 |
| CORD receipts (subtotal, tax, total, items) | 100 | 100 / 0 | 0.684 to 0.688 | 0.200 [0.120, 0.280] | 0.370 | 8 of 99 |
| SROIE receipts (supplier, date, total) | 347 | 347 / 0 | 0.786 to 0.944 | 0.599 [0.545, 0.654] | not labelled | not measurable |

- Splitting multi-invoice PDFs: boundary F1 0.993 [0.977, 1.000] over 29 streams with 67 cut points.
- Register reconciliation: 23 of 24 injected mismatches found, 5 false alarms on 80 clean invoices (all day and month swaps in extracted dates). This is a re-run after a harness bug. The extraction and reconciliation logic were unchanged, but the re-run used a rebuilt image (build_id 2532a9a7c993 instead of the frozen 409b088033dc) that adds a post-freeze fix for error pickling.
- One 1000-page PDF (727 invoices): completed with no failures in 4359.294 s on an RTX PRO 6000, boundary F1 0.998, field accuracy 0.949.
- Speed on the RTX 4090: 9.585 synthetic documents per minute at 12 in flight; one document at a time, 19.802 s p50 and 83.166 s p95 per document (19 documents). Cost per document has no price on the local model; a synthetic document uses about 9,050 input and 2,460 output tokens.
- Turning grounding off raises all fields correct to 0.625, because grounding refuses some correct values it cannot find printed exactly; on CORD it is what keeps amounts misread by a factor of 1000 out of the data. Every receipt goes to review, mainly because receipts lack required invoice fields.
- No cloud model was evaluated. Confidence scores use hand-set coefficients.

### Three-way comparison (same held-out sets, two more runs)

The same frozen pipeline was run twice more with the LLM served from NVIDIA DGX Spark (GB10): once with the same Qwen3.5-9B, once with Qwen4-35B-A3B. The document pipeline ran on the x86 host's CPU in both. Serving setup and concurrency differ per dataset, both DGX runs used a newer build whose routing changes which documents go to review, and speeds are not comparable across columns. Per-dataset tables, settings and caveats: [docs/evaluation/SUMMARY.md](docs/evaluation/SUMMARY.md#three-way-comparison-added-2026-12-15).

| Dataset (denominator) | Qwen3.5-9B, RTX 4090 (published) | Qwen3.5-9B, DGX Spark | Qwen4-35B-A3B, DGX Spark |
|---|---|---|---|
| Synthetic clean: all fields correct (96) | 0.396 [0.302, 0.490] | 0.385 [0.292, 0.479] | 0.448 [0.344, 0.542] |
| Synthetic clean: line-item F1 (2167 rows) | 0.940 | 0.982 | 0.777 |
| Synthetic scans: all fields correct (96) | 0.010 [0.000, 0.031] | 0.000 [0.000, 0.000] | 0.031 [0.000, 0.073], 15 of 96 failed |
| Synthetic scans: line-item F1 (2167 rows) | 0.377 | 0.375 | 0.172 |
| CORD: all fields correct (100) | 0.200 [0.120, 0.280] | 0.190 [0.110, 0.270] | 0.260 [0.180, 0.350] |
| SROIE: all fields correct (347) | 0.599 [0.545, 0.654] (RTX PRO 6000) | 0.597 [0.542, 0.651] | 0.683 [0.634, 0.732] |
| Splitting: boundary F1 (29 streams, 67 cuts) | 0.993 [0.977, 1.000] | 0.993 [0.977, 1.000] | 0.993 [0.977, 1.000] |
| Register: detected of 24 / false alarms of 80 | 23 / 5 | 23 / 5 | 22 / 4 |
| 1000-page file: boundary F1 / field accuracy | 0.998 / 0.949 (RTX PRO 6000) | 0.996 / 0.947 | 1.000 / 0.976, 1 document failed |

Qwen4-35B-A3B reads header fields better (SROIE, CORD amounts, synthetic headers), but on 22 of the 30 clean synthetic documents with 60 line items it returned only the rows of page 1, and 15 long scans failed with request timeouts on the hosted endpoint. On the four document datasets the 9B on DGX Spark matches the published 9B on all fields correct within one document.

## Repository map

| Path | What it is |
|---|---|
| [`services/core/`](services/core/README.md) | The API and the worker: auth, upload, pipeline, AI providers, validation, search, review, reconciliation |
| [`services/parser/`](services/parser/README.md) | The sandbox that opens every uploaded file |
| [`services/ocr/`](services/ocr/README.md) | Page reader: RapidOCR by default, PaddleOCR-VL opt-in |
| [`web/`](web/README.md) | The Next.js review app |
| [`eval/`](eval/README.md) | Synthetic invoice generator, dataset loaders and the evaluation harness |
| [`infra/`](infra/README.md) | The Postgres image, database roles, and how secrets are made |
| [`docs/`](docs/README.md) | Architecture, schema, features, security, walkthrough |
| `scripts/` | `check_private_mode.sh`, `test_report.py`, `erd.py` (the schema diagram), `demo_seed.py` (`make demo`), and `probes/`, one-off measurements used while choosing the readers and the local model |
| `compose.yaml`, `compose.gpu.yaml`, `compose.private.yaml`, `compose.cpu-limits.yaml`, `compose.test.yaml`, `compose.test-services.yaml` | The stack, the GPU overlay, private mode, optional CPU caps, the test stack and its real parser, OCR and embedding services |
| `Caddyfile`, `Makefile`, `.env.example` | Edge config, common commands, settings you can override |

## Documentation

| Document | Covers |
|---|---|
| [`docs/architecture.md`](docs/architecture.md) | Services, networks, the pipeline stage by stage, queues, the failure model, security boundaries |
| [`docs/schema.md`](docs/schema.md) | The entity-relationship diagram generated from the models, and every table |
| [`docs/walkthrough-script.md`](docs/walkthrough-script.md) | The 6 to 8 minute recording script |
| [`docs/features/`](docs/features/) | One page per feature: what it does, how, its limits and its tests |
| [`docs/security.md`](docs/security.md) | What leaves the machine, private mode, container lockdown, secrets, scanning, the OWASP LLM and API tables with the test behind each control |
| [`docs/stack-verification.md`](docs/stack-verification.md) | Pinned versions, licences and the checks run on them |
| [`docs/test-results/SUMMARY.md`](docs/test-results/SUMMARY.md) | The last `make test-report` run |
| [`docs/README.md`](docs/README.md) | Index of everything under `docs/`, including the design spec and the interface contracts |

## Licences

Dependencies were chosen to be permissive (MIT, Apache-2.0, BSD, PostgreSQL, PSF). AGPL and non-commercial options were rejected, for example PyMuPDF, Redis 8, Garage and VectorChord. The one exception is psycopg (LGPL-3.0-only), the Postgres driver, used unmodified as a dynamically linked library. The models (Qwen3.5-9B, Qwen3-Embedding-0.6B, PaddleOCR-VL-1.8) and RapidOCR are Apache-2.0.

Evaluation data is downloaded on first use and never committed: CORD v2 is CC BY 4.0, and SROIE's licence is unclear, so it is never redistributed. The fonts bundled for synthetic invoices list their licences in `eval/synth/fonts/LICENSES.md`.
