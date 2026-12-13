# Database schema

One PostgreSQL 18 database, `docintel`, holds every row the system keeps. A second database on the same server, `docintel_dbos`, holds the workflow engine's queues and step history; DBOS creates and owns those tables (`make migrate` runs `dbos migrate`), so they are not shown here.

The diagram is generated from the SQLAlchemy models in [`services/core/src/docintel/db/models.py`](../services/core/src/docintel/db/models.py) by [`scripts/erd.py`](../scripts/erd.py). To regenerate it after a model change:

```bash
cd services/core && env -u PYTHONPATH uv run python ../../scripts/erd.py
```

Lines are real foreign keys. `corrections` and `audit_log` hold bare user and invoice IDs on purpose and have none: a referential action would run as the table owner and get around the app role's missing UPDATE and DELETE rights. Mermaid type names cannot hold spaces or brackets, so `NUMERIC(18,4)` prints as `NUMERIC_18_4` and `halfvec(1024)` as `HALFVEC_1024`.

```mermaid
erDiagram
    users ||--o{ api_keys : "user_id"
    users o|--o{ files : "uploaded_by"
    users ||--o{ search_requests : "user_id"
    users ||--o{ sessions : "user_id"
    files ||--o{ documents : "file_id"
    files ||--o{ pages : "file_id"
    files ||--o{ reconciliations : "left_file_id"
    files ||--o{ reconciliations : "right_file_id"
    documents o|--o{ extraction_runs : "document_id"
    documents ||--o| invoices : "document_id"
    documents o|--o{ stage_runs : "document_id"
    files ||--o{ stage_runs : "file_id"
    invoices ||--o{ line_items : "invoice_id"
    invoices o|--o{ reconciliation_items : "left_invoice_id"
    reconciliations ||--o{ reconciliation_items : "reconciliation_id"
    invoices o|--o{ reconciliation_items : "right_invoice_id"
    invoices ||--o{ validation_issues : "invoice_id"
    audit_log {
        UUID id PK
        UUID user_id
        TEXT action
        TEXT object_type
        UUID object_id
        INET ip
        TIMESTAMP_WITH_TIME_ZONE at
    }
    corrections {
        UUID id PK
        UUID invoice_id
        TEXT field_path
        JSONB old_value
        JSONB new_value
        UUID user_id
        TIMESTAMP_WITH_TIME_ZONE created_at
    }
    rate_counters {
        TEXT key PK
        TIMESTAMP_WITH_TIME_ZONE window_start PK
        INTEGER count
    }
    users {
        UUID id PK
        TEXT email
        TEXT password_hash
        TEXT role
        TEXT external_subject
        TIMESTAMP_WITH_TIME_ZONE disabled_at
        TIMESTAMP_WITH_TIME_ZONE created_at
    }
    worker_settings {
        SMALLINT id PK
        JSONB settings
        TIMESTAMP_WITH_TIME_ZONE updated_at
    }
    api_keys {
        UUID id PK
        TEXT key_sha256
        UUID user_id FK
        TEXT name
        TIMESTAMP_WITH_TIME_ZONE last_used_at
        TIMESTAMP_WITH_TIME_ZONE revoked_at
        TIMESTAMP_WITH_TIME_ZONE created_at
    }
    files {
        UUID id PK
        TEXT sha256
        TEXT original_name
        TEXT kind
        BIGINT size_bytes
        TEXT blob_prefix
        BYTEA wrapped_dek
        TEXT status
        TEXT error_code
        INTEGER page_count
        INTEGER run_no
        UUID uploaded_by FK
        TIMESTAMP_WITH_TIME_ZONE deleted_at
        TIMESTAMP_WITH_TIME_ZONE created_at
        TIMESTAMP_WITH_TIME_ZONE updated_at
    }
    search_requests {
        UUID id PK
        UUID user_id FK
        TEXT query
        DATE today
        TEXT status
        JSONB result
        TIMESTAMP_WITH_TIME_ZONE created_at
    }
    sessions {
        UUID id PK
        TEXT token_sha256
        UUID user_id FK
        TIMESTAMP_WITH_TIME_ZONE expires_at
        TIMESTAMP_WITH_TIME_ZONE created_at
    }
    documents {
        UUID id PK
        UUID file_id FK
        INTEGER page_from
        INTEGER page_to
        TEXT doc_type
        JSONB boundaries
        TEXT status
        TEXT error_code
        BOOLEAN uncertain_split
        TIMESTAMP_WITH_TIME_ZONE created_at
    }
    pages {
        UUID id PK
        UUID file_id FK
        INTEGER page_no
        TEXT source
        TEXT engine
        TEXT image_key
        INTEGER width
        INTEGER height
        JSONB lines
        JSONB quality
        DOUBLE_PRECISION mean_conf
        TIMESTAMP_WITH_TIME_ZONE created_at
    }
    reconciliations {
        UUID id PK
        UUID left_file_id FK
        UUID right_file_id FK
        TIMESTAMP_WITH_TIME_ZONE created_at
    }
    extraction_runs {
        UUID id PK
        UUID document_id FK
        TEXT provider
        TEXT model
        TEXT prompt_version
        INTEGER schema_version
        JSONB raw_output
        JSONB usage
        TEXT status
        TIMESTAMP_WITH_TIME_ZONE created_at
    }
    invoices {
        UUID id PK
        UUID document_id FK
        TEXT document_type
        TEXT invoice_number
        DATE invoice_date
        TEXT supplier_name
        TEXT customer_name
        NUMERIC_18_4 subtotal
        NUMERIC_18_4 tax
        NUMERIC_18_4 total
        TEXT currency
        TEXT supplier_norm
        TEXT number_norm
        JSONB field_meta
        TEXT review_status
        BOOLEAN needs_review
        INTEGER version
        TEXT search_text
        HALFVEC_1024 embedding
        TEXT embedding_model
        TIMESTAMP_WITH_TIME_ZONE created_at
    }
    stage_runs {
        UUID id PK
        UUID file_id FK
        UUID document_id FK
        INTEGER run_no
        TEXT stage
        TEXT stage_version
        TEXT status
        INTEGER attempt
        TIMESTAMP_WITH_TIME_ZONE started_at
        INTEGER duration_ms
        TEXT error_code
        JSONB metrics
    }
    line_items {
        UUID id PK
        UUID invoice_id FK
        INTEGER position
        TEXT description
        NUMERIC_18_4 quantity
        NUMERIC_18_4 unit_price
        NUMERIC_18_4 amount
        JSONB meta
    }
    reconciliation_items {
        UUID id PK
        UUID reconciliation_id FK
        UUID left_invoice_id FK
        UUID right_invoice_id FK
        TEXT outcome
        JSONB diffs
    }
    validation_issues {
        UUID id PK
        UUID invoice_id FK
        TEXT code
        TEXT severity
        TEXT field
        TEXT message
        JSONB details
        TIMESTAMP_WITH_TIME_ZONE resolved_at
        TIMESTAMP_WITH_TIME_ZONE created_at
    }
```

Migration `0001_initial` is the DDL of record: CHECK constraints, the `updated_at` trigger, grants and the `erase_corrections` function live only there. Migration `0002` adds `worker_settings` and lets `files.sha256` be NULL, which erasure sets. `tests/integration/test_schema.py` checks that the models and the migrated database agree on tables, columns, types, foreign keys, unique constraints and indexes.

## Conventions

- IDs are `uuidv7()`, generated by Postgres 18, so they sort by creation time.
- Timestamps are `timestamptz` in UTC.
- Money and quantities are `NUMERIC(18,4)` and travel through the API as decimal strings.
- Erasing a file (`DELETE /files/{id}`) deletes its reconciliations, documents and pages in one transaction; the foreign keys cascade from there to `extraction_runs`, `invoices`, `line_items`, `validation_issues` and `reconciliation_items`. The `files` row stays, with `deleted_at` set and its name, hash and key cleared, and its `stage_runs` keep their timings without `metrics`.

## Tables

| Table | Purpose | Notes |
|---|---|---|
| `users` | People who sign in | `role` is `viewer`, `reviewer` or `admin`. Email unique case-insensitively. `external_subject` is reserved for single sign-on; `disabled_at` blocks sign-in |
| `sessions` | Browser sessions | Only the SHA-256 of the cookie token is stored. 12 hours, never extended |
| `api_keys` | Keys for scripts (`dk_...`) | Only the SHA-256 is stored; a key acts with its owner's role. `revoked_at`, `last_used_at` |
| `files` | One row per uploaded file | `sha256` is unique among live rows, which is how a duplicate upload resolves to `duplicate_of`. `wrapped_dek` is the file's own key, wrapped by the master key; erasure nulls it and sets `deleted_at`. `kind` is `pdf`, `image`, `xlsx`, `xls` or `csv`. `run_no` goes up with each reprocess, and every pipeline write checks it. `status` and `error_code` are what the Files screen shows |
| `pages` | One row per page of a PDF or image, or per sheet turned into a page | `source` is `text_layer`, `ocr` or `sheet`; `engine` names the reader. `lines` holds the numbered lines (`p3l7`) with their boxes and confidences, `quality` the figures that decided whether OCR was needed. `image_key` points at the encrypted PNG |
| `documents` | One logical document inside a file (an invoice, a receipt) | `page_from` and `page_to`; `boundaries` records how each split was decided and how sure it was; `uncertain_split` marks a doubtful boundary for the filmstrip |
| `extraction_runs` | Every model call made for a document, and the smart-search parse calls, which belong to no document | `provider`, `model`, `prompt_version` (the prompt file's hash), `schema_version`, the raw answer and `usage` (tokens, cost, latency). Stored before anything else happens, so a retry never pays twice. The LLM trace of the system |
| `invoices` | The extracted record, one per document | The nine fields as typed columns; `supplier_norm` and `number_norm` for duplicate detection and fuzzy search (trigram indexes); `field_meta` per field: confidence, source (`model`, `human`, `sheet`), evidence boxes, the text read, the signals, a rejected candidate with its reason. `review_status` and `needs_review` drive the queue; `version` is the compare-and-swap counter behind `If-Match`. `search_text` has a BM25 index and `embedding` an HNSW index |
| `line_items` | The rows of an invoice | `position` is unique per invoice; `meta` holds the row's evidence and its source (`human` once a reviewer edited it, which a re-extraction then leaves alone) |
| `validation_issues` | Problems found on an invoice | `code` (for example `totals_mismatch`, `duplicate_invoice`), `severity` `error`, `warning` or `info`, the field, and `details` the web app writes sentences from. `resolved_at` closes one |
| `corrections` | Every change a reviewer made, field by field | Append-only: the app role has no UPDATE or DELETE. Erasure removes rows only through `erase_corrections`, and only for invoices already deleted |
| `stage_runs` | One row per stage attempt | File, document (kept when documents are replaced), `run_no`, stage, `stage_version`, status, attempt, duration, error code, `metrics`. The file page's timeline and the Operations latency table come from here |
| `reconciliations` | A stored comparison of two files | A snapshot: later corrections do not change it. Deleted when either file is erased |
| `reconciliation_items` | One pair (or unpaired invoice) in a comparison | `outcome` is `match`, `mismatch`, `missing_left` or `missing_right`; `diffs` holds the differing values side by side |
| `audit_log` | Sign-ins, invoice views, corrections, decisions, erasures | Append-only and IDs only (user, action, object, address), so rows outlive erasure without keeping document content |
| `search_requests` | Smart-search queries waiting for the worker to parse | The api inserts the row and enqueues its ID; the worker writes `result`. Purged after an hour by `docintel.cli retention` |
| `worker_settings` | One row: the settings the worker runs with | Published at worker startup; `GET /config` reports it, and the evaluation records it with each run |
| `rate_counters` | Fixed-window counters for login and upload limits | Kept in Postgres so limits hold across replicas. Login keys are an HMAC of the email and address, never the values |

## Roles

Migrations run as `docintel_owner`. The api and worker connect as `docintel_app`, which can read and write the application tables but cannot update or delete `audit_log` or `corrections`. How the roles and their passwords are created: [`infra/README.md`](../infra/README.md).
