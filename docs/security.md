# Security

How the system protects the documents it reads, and how each control is tested. Feature-level detail (auth, erasure, logging) is in [features/security-and-privacy.md](features/security-and-privacy.md); the design is spec §14.

Every uploaded file is treated as hostile, and every word in it as an attempt to instruct the model. Invoices carry names, bank details and amounts, so the second concern is where that text goes.

## What leaves the machine

**Cloud mode** (`LLM_PROVIDER=claude`, the default). The worker, and only the worker, sends to the Claude API (Opus 5.5 by default, which is eligible for zero data retention; Fable 5.2 is not; `ANTHROPIC_INFERENCE_GEO` sets the region):

- the text lines of the pages being read, each tagged with a line ID, inside the untrusted-document block;
- page images (PNG, re-encoded by the sandbox), up to 8 per call (`EXTRACT_SEND_IMAGES=always` by default; `ocr_pages` or `never` sends fewer);
- the prompts and the JSON schema;
- for **smart search**, the query text the user typed and today's date.

Never sent: file names, user names or emails, IDs of rows in the database, secrets. Nothing else leaves at run time: Next.js telemetry is off, the model servers run with `HF_HUB_OFFLINE=1`, and Caddy uses its own internal CA (no ACME). Image pulls, `make models` and `make scan` reach the internet at install or maintenance time only.

**Private mode** sends nothing; see below.

## Private mode

```
docker compose -f compose.yaml -f compose.gpu.yaml -f compose.private.yaml up -d
```

Enforced twice (spec §14):

1. `compose.private.yaml` takes `egress` away from the worker (`networks: !override [data, sandbox, ai]`). Every other network is `internal`, so no container but Caddy has a route out, and Caddy has one only so Docker can publish its port.
2. api and worker start with `PRIVATE_MODE=true`. The settings check refuses any provider but `local` before the API serves a request or the worker starts DBOS, and the provider factory checks again. `LLM_PROVIDER` defaults to `local` in the overlay; `LLM_PROVIDER=claude` is passed on unchanged, so the stack refuses to start instead of quietly running something else.

Smart search and every extraction call then go to the local vLLM server; query embeddings come from the local `embed` service in every mode.

`scripts/check_private_mode.sh` proves it on a fresh stack: the worker cannot open `https://api.anthropic.com` or a raw socket to `1.1.1.1:443`, api and worker exit with `PRIVATE_MODE forbids cloud LLM providers` when started with `LLM_PROVIDER=claude`, and `test_hardening.py` passes against that stack.

## Containers

Every service in `compose.yaml`, `compose.gpu.yaml` and `compose.private.yaml`, the one-off `migrate` job included:

- read-only root filesystem, writable `tmpfs` only where needed;
- `cap_drop: [ALL]`, `no-new-privileges`;
- a non-root user (`10001`, `1000` for Caddy and web, `postgres` for the database);
- `init: true`, so PID 1 reaps orphaned children (Caddy's healthcheck used to leak one zombie `ssl_client` per run until it hit its process limit and went unhealthy after about 70 minutes);
- a memory limit, a process limit and a health check (`migrate` has none, it exits).

CPU limits are in `compose.cpu-limits.yaml`, because Docker on the development host has no CFS bandwidth controller. `embed: 4` is sized from a measurement: four concurrent 32-text batches drew 3.4 to 6.2 cores and 2.4 GB. The worker peaked at 0.77 core and 330 MB with 46 files in flight (parsing and OCR run in their own services), so `worker: 2` leaves headroom for the LLM-bound stages.

### Exceptions, each allowed by `test_compose_services_are_locked_down`

| Service | Exception | Why |
|---|---|---|
| worker, migrate | image `docintel-core` is not pinned by digest | Built here by the `api` service from pinned bases; the two reuse that tag so they never race the build |
| vllm-llm, vllm-ocr | `/tmp` tmpfs mounted with `exec` (4 GB and 2 GB) | Triton JIT-compiles kernels into `/tmp` and loads them from there |
| vllm-llm, vllm-ocr | `pids_limit: 1024` | vLLM runs about 270 threads |
| parser, ocr, embed | `/tmp` is `noexec,nosuid` and size-capped | Not an exception: listed because their scratch space is the only writable path |

### Networks

All internal except `public` (Caddy) and `egress` (the worker, cloud mode only). `test_compose.py` and `test_hardening.py` fail if anything else gets a route out. The api never joins `ai` or `sandbox`: it reaches the embedder over `search` and the parser or model servers not at all. The parser sits on `sandbox` alone and holds no secrets, no environment file and no volume.

## Secrets

Files under `./secrets`, created by `make secrets` and mounted at `/run/secrets`: `db_password`, `db_owner_password`, `db_app_password`, `database_url`, `master_key`, `session_secret`, `s3_access_key`, `s3_secret_key`, `s3_config`, `seaweedfs_security`, and `anthropic_api_key` (an empty file unless you use the cloud provider; only the worker mounts it, and an empty file counts as no key). `.env.example` lists setting names only. No compose service carries a secret in its environment (`test_secrets_are_files_never_environment`).

The owner password used for migrations is read inside the migrating process (`alembic/env.py`, `python -m docintel.cli migrate-dbos`), so it never appears in a process list (`test_migrate_keeps_the_owner_password_out_of_argv`).

## Images, scanning and SBOM

- Every `FROM` and `COPY --from=<image>` in the five Dockerfiles and every third-party image in the compose files is pinned by digest (`test_dockerfiles_pin_every_base_image_by_digest`, `test_compose_services_are_locked_down`). Model weights are pinned by Hugging Face revision; `make models` downloads them once and the model servers run offline (`test_model_servers_never_download`).
- Python dependencies are locked with hashes in each service's `uv.lock`; web dependencies in `pnpm-lock.yaml`.
- `make scan` runs Trivy (pinned image) on every image this repo builds and fails on any CRITICAL finding not listed in `.trivyignore` with its reason. `make sbom` writes one SPDX JSON per built image to `sbom/` with Syft. Both run as containers through the Docker socket; no install needed.

Scan of 2026-12-13 (Trivy 0.77.0): 0 CRITICAL in all five images after these fixes: the Python images moved from Debian 12 to 13 (bookworm's `libsqlite3-0` CVE-2025-7458, `zlib1g` CVE-2023-45853 and `libglib2.0-0` CVE-2026-58016 have no fix there), the database image moved to `postgres:18.7-trixie` and drops the unused `gosu` (Go runtime CVE-2025-68121), the core service moved to Pillow 13.0.0 (five CRITICAL CVEs in 12.3.0), and the web image drops npm (its bundled `tar`).

Accepted, in `.trivyignore`: **CVE-2026-6653** (`libxml2` in the database image, no fixed Debian package). PostgreSQL links libxml2 for its SQL/XML functions only; the app sends no XML and its role runs only the app's parameterised statements.

Remaining HIGH findings with a fix available are Debian point releases (`openssl`, `libc6`, `libzstd1`) and `msgpack`, `setuptools`, `urllib3` in the Python images. They go away with the next base-image digest bump and a rebuild. The third-party images (vLLM, TEI, SeaweedFS, Caddy) are pinned but not part of `make scan`.

## The edge

Caddy terminates TLS and adds HSTS, `nosniff` and `Referrer-Policy: no-referrer` to every response and removes `Server`. Content-Security-Policy (contracts §6):

- HTML pages: the web app's per-request nonce policy (`default-src 'self'; script-src 'self' 'nonce-…' 'strict-dynamic'; … frame-ancestors 'none'; object-src 'none'`).
- `/api/*`: `default-src 'none'; frame-ancestors 'none'`, stricter than the pages because the API never serves HTML.
- Anything else the web app sends without a policy (assets outside its middleware), and Caddy's own error pages: `default-src 'self'; frame-ancestors 'none'`.

Tested by `test_security_headers` (this file's stack) and `test_edge_headers` (the dev stack). The OpenAPI document needs a signed-in caller; `make gen-api` builds it from the code.

## Upload limits

All configurable (spec §18); the parser enforces them on the bytes, not the name or the client's MIME type.

| Limit | Default |
|---|---|
| File size | 500 MB (`MAX_FILE_MB`), enforced while streaming: the api writes to the blob store and aborts with 413 once `MAX_FILE_MB` is passed (the parser separately reserves the declared size before it reads a byte) |
| PDF pages | 2000 (`MAX_PDF_PAGES`) |
| Image size | 100 megapixels (`MAX_IMAGE_MP`) |
| Workbook | 1 GB uncompressed (`MAX_WORKBOOK_MB`), 2 million cells (`MAX_WORKBOOK_CELLS`) |
| CSV | 200 MB (`MAX_CSV_MB`) |
| Files per request | 50 |
| Files per user per day | 2000 (`UPLOAD_DAILY_LIMIT`), counted by the api as each part starts; over it, 429 `rate_limited` |
| Parse time | 120 s per file (`PARSE_TIMEOUT_S`), 60 s per page render |
| Parse child | 1.5 GB address space, 64 MB file output, 2 per parser worker |

Refused outright: encrypted PDFs (a password to open), macro workbooks, archives whose declared sizes break the limits.

## OWASP Top 10 for LLM Applications (2025)

| Item | Control | Test that proves it |
|---|---|---|
| LLM01 Prompt injection | Document text goes inside a `<document>` block the model cannot close or forge line IDs in; every prompt says the document is data; no tools; schema-constrained output; grounding nulls any value not printed on the cited lines; the visible-text re-check (below); `suspicious_content` flag | `test_every_prompt_states_the_untrusted_data_rules`, `test_layout_rows_cannot_be_forged_and_gaps_survive`, `test_value_the_page_does_not_show_is_nulled`, `test_injection_looking_query_is_data` |
| LLM02 Sensitive information disclosure | Private mode; cloud calls carry page content and query text only; no document text in logs, workflow arguments or step results | `test_private_overlay_gives_nothing_but_caddy_a_route_out`, `test_api_and_worker_refuse_a_cloud_provider_in_private_mode`, `test_document_text_never_reaches_logs_or_workflow_tables`, `test_json_line_carries_extras_but_not_exception_text` |
| LLM03 Supply chain | Images pinned by digest, model weights by revision and loaded offline, locked dependencies with hashes, `make scan`, `make sbom` | `test_dockerfiles_pin_every_base_image_by_digest`, `test_compose_services_are_locked_down`, `test_model_servers_never_download`, `make scan` |
| LLM04 Data and model poisoning | No training or fine-tuning on user data; corrections are stored, never fed back to a model; calibration uses the synthetic set only; weights pinned by revision | `test_model_servers_never_download` (pinned, offline weights) |
| LLM05 Improper output handling | Output validated by strict Pydantic models (every key required, extras forbidden), never rendered as HTML, never built into SQL; arithmetic recomputed in code | `test_every_object_requires_every_key_and_forbids_extras`, `test_local_invalid_json_retries_once_then_fails`, `test_line_arithmetic` |
| LLM06 Excessive agency | The model has no tools and no network of its own; it can only return JSON | `test_every_object_requires_every_key_and_forbids_extras` |
| LLM07 System prompt leakage | Prompts hold no secrets, keys or user data (they live in the repository); output goes only into schema fields, so a leaked prompt has nowhere to appear | `test_prompt_version_is_stable_and_unknown_names_fail` |
| LLM08 Vector and embedding weaknesses | Vectors live in the invoice's own row and are erased with it; the embedder is local in every mode; the api reaches it over its own network | `test_erasure_removes_everything_derived`, `test_query_is_embedded_with_instruction` |
| LLM09 Misinformation | Grounding, abstention (null rather than guess), a second reader, confidence routing to human review | `test_ungrounded_model_value_is_stored_as_null`, `test_repaired_value_must_ground`, `test_arith_agrees_with_confidence` |
| LLM10 Unbounded consumption | File, page, pixel and cell caps; parse timeouts; `llm` queue rate limit (`LLM_RPM`) and concurrency; at most 3 repair calls per document; context-window caps | `test_oversize_is_413`, `test_repair_is_targeted_and_bounded`, `test_huge_sheet_costs_one_call`, `test_local_max_tokens_capped_by_remaining_context` |

## OWASP API Security Top 10 (2023)

| Item | Control | Test that proves it |
|---|---|---|
| API1 Broken object level authorization | One organisation per deployment: every signed-in user may see every document their role allows; there are no per-user objects to cross. Object IDs are random UUIDs | `test_every_route_checks_a_role` |
| API2 Broken authentication | Argon2id; opaque session in a `__Host-` cookie (HttpOnly, Secure, SameSite=Strict), only its SHA-256 stored; same timing for unknown and wrong; per-IP and per-email login caps; Origin check on cookie writes; API keys stored hashed | `test_login_sets_hardened_cookie`, `test_sixth_bad_login_in_a_minute_is_429`, `test_per_ip_login_cap_runs_before_the_lookup`, `test_cookie_post_with_foreign_origin_is_403`, `test_revoked_api_key_is_rejected` |
| API3 Broken object property level authorization | Response models list their fields; validation errors name fields and never echo input; writes take named fields with `If-Match` | `test_if_match`, `test_invoice_version_compare_and_swap` |
| API4 Unrestricted resource consumption | Upload limits above, open paths capped at 4 KiB of body, login caps, parser and OCR admission limits (503 busy) | `test_open_path_caps_chunked_body`, `test_declared_size_is_reserved_before_any_byte_arrives`, `test_third_concurrent_child_gets_503_while_healthz_answers` |
| API5 Broken function level authorization | Deny by default: every route needs a caller and declares its minimum role | `test_every_route_requires_auth`, `test_every_route_checks_a_role`, `test_require_role_forbids_lower_roles` |
| API6 Unrestricted access to sensitive business flows | Erasure and config are admin-only; erasure refuses a file in flight; every decision is audited | `test_erasure_refused_while_processing`, `test_erasure_removes_corrections_and_keeps_audit` |
| API7 Server-side request forgery | The api fetches no caller-supplied URL; every outbound address is a fixed setting; the api has no route out | `test_only_caddy_and_the_worker_have_a_route_out`, `test_private_overlay_gives_nothing_but_caddy_a_route_out` |
| API8 Security misconfiguration | Locked-down containers, security headers, no interactive docs, `/metrics` not forwarded and admin-only, secrets as files | `test_compose_services_are_locked_down`, `test_security_headers`, `test_metrics_is_internal_and_admin_only`, `test_secrets_are_files_never_environment` |
| API9 Improper inventory management | One versioned prefix (`/api/v1`); the OpenAPI document needs a session; a test walks every route | `test_only_openapi_json_is_served`, `test_every_route_requires_auth` |
| API10 Unsafe consumption of APIs | Model, parser and OCR responses are parsed into typed models; their errors map to typed codes; nothing they return is trusted as an instruction | `test_claude_http_errors_are_typed`, `test_parser_422_is_permanent_with_its_reason`, `test_every_object_requires_every_key_and_forbids_extras` |

## Hidden text: what is guaranteed and what is not

A PDF can draw one glyph while its text layer reports another, or carry text no one can see. The parser's hidden-text detection is a best-effort filter (contracts §7). The guarantee sits downstream, in the core's `ground` stage: every value grounded on a text-layer line is checked against the page image. The cited lines are cropped from the stored page PNG, OCR'd once without rotation, and grounded again; if the OCR reading disagrees, the value is nulled with reason `not_visible`, the document is flagged `suspicious_content` and goes to review.

Residual risks:

- Hidden text still reaches the prompt. It cannot become a stored value, but it can try to steer the model, for example towards a different visible number. Grounding and human review are the controls.
- The re-check compares with the same tolerance as grounding (OCR confusions such as `O`/`0`), so a lie confined to those confusable glyphs can pass.
- Spreadsheet cells are read as stored; workbooks have no page image to check against.

## Known gaps and deployment notes

- **Cloud-mode egress is not filtered.** On `egress` the worker can reach any host, not only `api.anthropic.com`. Use private mode, or an egress proxy or firewall rule, where that matters.
- **SeaweedFS S3 gRPC port.** The S3 gateway also listens on 18333 (gRPC), reachable from the `data` network (api, worker, db). SeaweedFS has no switch to turn it off (`-s3.port.grpc=0` still binds 18333; `-1` crashes). Closing it needs gRPC mTLS in `security.toml`; not done.
- **Rootless Docker hides client IPs.** Its default port driver makes every request arrive from one address, so per-IP login caps and audit addresses see the gateway. Use the `slirp4netns` port driver with source-IP propagation, or rootful Docker, in production.
- **Test stacks share the dev secrets.** `make up-test` reads the same `./secrets`; they are local, random and never leave the machine, but a test project is not a separate trust domain.
- **Image tags.** Locally built images are tagged `docintel-core:dev` and `docintel-db:dev`; set `DOCINTEL_TAG` to give a second compose project its own tags.
- **Several worker replicas** need distinct DBOS executor IDs (`DBOS__VMID`), or each would recover the other's workflows.
- **Parser cache.** The parser keeps uploaded originals in its `tmpfs` cache (1 GB, least recently used first) until evicted or restarted; erasure does not evict them. The cache is in memory, in a container with no network but `sandbox`.
- **Database at rest** relies on disk encryption (not done by the app); stored files are encrypted per file (SSE-C).

## Not built (spec §14)

- **Antivirus scanning.** Defence in depth only; the sandbox and re-encoding to PNG are the primary control.
- **PII redaction.** Names, amounts and account details are the extraction targets, so redaction before extraction would destroy the task. Private mode is the answer when they must not leave the machine.
- **GDPR and SOC 2.** Mostly process. The audit log, erasure, retention and access control are the technical evidence.
