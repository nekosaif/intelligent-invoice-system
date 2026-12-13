# Security and privacy

Invoices hold names, addresses, bank details and amounts, and the files come from outside. The design assumes any uploaded file may be hostile and any text in it may try to instruct the model. This page lists what the code and the compose files enforce today. What is not built is in `docs/security.md`, "Not built". The per-user daily upload limit (`UPLOAD_DAILY_LIMIT`) is enforced by the API.

## Untrusted files are parsed in a sandbox

- Only the `parser` container opens uploaded bytes. It has no secrets, no environment file, no volumes, and one internal network shared with the worker alone.
- Inside it, each parse runs in a child process capped at 1.5 GB of memory and 64 MB of file output, killed at its deadline. A crash costs one child.
- The file type is decided from the bytes, never from the name. Encrypted PDFs, macro workbooks, zip bombs, pixel bombs and oversized files are refused with a reason code.
- The browser never parses a PDF. Pages are shown as PNGs the sandbox rendered.

Details: `services/parser/README.md`.

## Networks

Every network except `public` and `egress` is marked internal in `compose.yaml`, so containers on it have no route out. A unit test (`services/core/tests/unit/test_compose.py`) fails if any service other than Caddy and the worker joins a network with a route out, and `test_hardening.py` checks that private mode leaves Caddy alone.

| Network | Members | Purpose |
|---|---|---|
| `public` | caddy | Publishes `127.0.0.1:8443` by default (`EDGE_BIND`, `EDGE_PORT`) |
| `egress` | worker | The Claude API in cloud mode; removed by `compose.private.yaml` |
| `edge` | caddy, web, api | Caddy to the app and the API |
| `data` | api, worker, migrate, db, blob | Database and blob store |
| `sandbox` | worker, parser | File parsing |
| `ai` | worker, ocr, embed, vllm-llm, vllm-ocr | Model servers |
| `search` | api, embed | Query embeddings, so the API never joins `ai` |

The API cannot reach the parser, the OCR service or the LLM. The database and blob store publish no ports in the dev stack.

In cloud mode the worker's route out is not filtered to the Claude API; see `docs/security.md`, "Known gaps".

## Containers

Every service runs with a read-only root filesystem, all Linux capabilities dropped, `no-new-privileges`, a non-root user, an init process that reaps orphans, a process limit, a memory limit and a health check. Model weights for `embed` and the vLLM servers come from `make models`, mounted read-only from the host cache with Hugging Face offline mode on, so nothing is downloaded at runtime. Every third-party image and every Dockerfile base is pinned by digest; `make scan` (Trivy) fails on CRITICAL findings and `make sbom` (Syft) writes an SBOM per image. The exceptions (vLLM's executable `/tmp`, the shared core image) are listed in `docs/security.md`.

## The edge

Caddy terminates TLS (its own local CA for `localhost`) and adds HSTS, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`, and removes the `Server` header. API responses, errors included, carry `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'`. HTML pages get a per-request nonce policy from the web app (`web/README.md`). Anything the web app sends without a policy, and Caddy's own error pages, get `default-src 'self'; frame-ancestors 'none'`. `/metrics` is not forwarded. The OpenAPI document needs a signed-in caller.

## Authentication and roles

- Deny by default: every API path except login, health, readiness and the OpenAPI document needs a caller, checked before routing and before the body is read. Open paths accept at most 4 KiB of body. Websockets are refused.
- Passwords are hashed with Argon2id. Unknown, disabled and wrong-password logins take the same time, and at most 4 password checks run at once.
- Five failed logins per minute per address and email pair, then 429. Before the user is even looked up, at most 30 failed logins per minute per client address, so trying many different emails is stopped too, and attempts past that cap write no audit rows. The counter keys and failed-login audit rows hold an HMAC of the email and address, not the values.
- Sessions are opaque tokens in a `__Host-session` cookie (HttpOnly, Secure, SameSite=Strict), valid 12 hours, never extended. Only their SHA-256 is stored. Writes with a cookie must carry the app's own `Origin`.
- API keys (`dk_...`) are shown once and stored as SHA-256.
- Roles: viewer, reviewer, admin. Every route declares its minimum role, and a test walks every route to check it does.
- Invoice writes need `If-Match` with the current version, so stale screens cannot overwrite newer data.

## Encryption at rest

Every stored file and page image is encrypted by the blob store with its own 256-bit key (S3 SSE-C). Each key is stored in the database wrapped with AES-256-GCM under a master key that lives in `secrets/master_key`, bound to its file's storage prefix. SeaweedFS's internal volume and filer traffic is signed with JWT keys, and the app's S3 identity has no admin rights.

Not encrypted by the application: the rows in Postgres, which include extracted values and the text lines of each page. Those rely on the host's disk encryption.

## Logs and stored traces

- Application logs are JSON with IDs, stage names, durations and error codes. They never include document text, file names, emails or passwords.
- Database errors hide bound parameters, so a failed statement does not print the values it carried.
- The access log drops query strings, which can hold search terms.
- Validation errors name the fields that failed and never echo the input.
- The parser and OCR services log exception types only, without messages or tracebacks.
- Workflow arguments and step results stored by DBOS are IDs, numbers and error codes. Smart-search query text stays in a `search_requests` row that is deleted after use (`search.md`).
- The AWS SDK loggers are pinned to WARNING, because at DEBUG they print the encryption key header.
- The audit log records who did what to which object (IDs and action names) and cannot be changed or deleted by the app's database role. Neither can `corrections`.

## Model inputs

Document text is sent to the model inside a `<document>` block it cannot close or forge line IDs in, and every prompt states that the document is untrusted data whose instructions must be ignored. The extractor has no tools and no network access of its own; its output is held to a strict schema. Grounding then nulls any value that is not printed on the lines the model cited (`grounding-and-confidence.md`). Hidden text in PDFs is filtered by the parser on a best-effort basis.

The visible-text check closes that gap for stored values. After grounding, the cited text-layer lines are cropped from the page image, read by the OCR service, and a value the image does not show is nulled with reason `not_visible` and the invoice is flagged `suspicious_content` (`pipeline/visible.py`). Hidden text can still reach a prompt; it cannot reach a stored digit. The re-check matches text fuzzily, so a one-letter difference in a name between the text layer and the image passes, and the text layer's spelling is stored.

## Erasure and retention

`DELETE /api/v1/files/{id}` (admin) erases a file and everything derived from it. In one database transaction it locks the file row, takes the duplicate-detection locks of its invoices (as a correction does), deletes the reconciliations that name the file, its documents (and with them the invoices, line items, issues, extraction runs, embeddings and search text) and its pages, removes the corrections of those invoices through the `erase_corrections` function (the app role has no other way to delete corrections), re-checks duplicates on any invoice that was flagged against an erased one, clears the stage rows' metrics (they can hold sheet names), sets `deleted_at`, nulls the wrapped key and the file hash and blanks the original file name, and writes one audit row with the admin's ID and the file's ID. After the commit it deletes the stored original and page images. If that fails, the failure is logged with IDs only and the next retention run deletes them; without the wrapped key the objects cannot be decrypted anyway, including copies in backups. A file being processed is refused with 409 `busy`; an unknown or already erased file is 404. Afterwards no API route returns anything about the file.

`python -m docintel.cli retention` (run daily from cron, see `services/core/README.md`) is safe to run any number of times. It (1) erases, as above, live files uploaded more than `RETENTION_DAYS` days ago when that setting is set (by default nothing is erased automatically; the value must be a positive whole number or the services refuse to start; a file being processed waits for the next run); (2) deletes the stored objects of every erased file, which retries any failed delete; (3) purges smart-search requests older than an hour and expired rate-limit windows. A failed erase or blob delete is logged with IDs and the run carries on; it prints counts only and exits 1 at the end if anything failed.

Kept after erasure: the `files` row itself (ID, size, timestamps, with the name and hash blanked and the key gone), stage timings, and audit rows. The SHA-256 is removed, so the row cannot show that a known file was once uploaded.

## Private mode

`compose.private.yaml` takes the worker off `egress` and starts api and worker with `PRIVATE_MODE=true`, which makes the settings refuse any LLM provider but the local one before either starts; the provider factory checks again. `LLM_PROVIDER=claude` with the overlay stops the stack rather than being replaced. `scripts/check_private_mode.sh` proves it on a fresh stack: no HTTPS or raw socket out of the worker, and both services refuse `LLM_PROVIDER=claude`.

## Secrets

Secrets are files under `./secrets` (`make secrets`), mounted at `/run/secrets`; none is an environment variable. The Anthropic key goes in `secrets/anthropic_api_key` (empty in local mode, mounted on the worker only). Migrations read the owner password inside the process, so it never shows in a process list.

## Where the code lives

- `compose.yaml`, `compose.private.yaml`, `Caddyfile`, `web/src/proxy.ts`: networks, container hardening, private mode, headers.
- `docs/security.md`: the controls, their tests, the scan results and the known gaps.
- `services/core/src/docintel/auth/`: authentication, roles, rate limits, audit.
- `services/core/src/docintel/blob.py`: encryption at rest.
- `services/core/src/docintel/api/erasure.py` and `cli.py` (`retention`): erasure and retention.
- `services/core/src/docintel/logging.py`, `db/session.py`: log and error hygiene.
- `services/core/alembic/versions/0001_initial.py` and `infra/postgres/init.sql`: database roles and grants.

## How it is tested

- `services/core/tests/unit/test_compose.py`: only Caddy and the worker have a route out.
- `services/core/tests/integration/test_hardening.py`: every container locked down, every base image pinned, secrets as files, private mode, readiness needs the schema, and (against a running stack) the security headers and no document text in logs or DBOS tables. `scripts/check_private_mode.sh` runs it against a private stack.
- `services/core/tests/integration/test_auth.py`: login, rate limits, timing paths, sessions, API keys, origin checks, and a role check on every route.
- `services/core/tests/unit/test_blob_keys.py` and `tests/integration/test_blob.py`: key wrapping and encrypted storage.
- `services/core/tests/unit/test_logging.py`: log format and query-string removal.
- `services/core/tests/integration/test_review_api.py` (`test_erasure_*`, `test_retention`): nothing about an erased file stays readable through the API, its blobs, corrections and reconciliations are gone, the audit row holds IDs only, 409 while processing, and the retention sweep.
- `services/core/tests/integration/test_smart_search.py`: smart-search query text never reaches DBOS's tables or the logs.
- `services/core/tests/integration/test_schema.py`: grants, including that the app role cannot change audit rows or corrections, and that `erase_corrections` is the only delete path and spares live invoices.
- `services/parser/tests/test_hardening.py` and `test_sandbox_limits.py`: hostile files, crashes, timeouts and limits.
