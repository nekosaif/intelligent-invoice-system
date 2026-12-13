"""Initial schema (spec §11, contracts §1-2).

Revision ID: 0001
Revises:
Create Date: 2026-12-13
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

_TABLES = """
CREATE TABLE users (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  email text NOT NULL,
  password_hash text,
  role text NOT NULL CHECK (role IN ('viewer', 'reviewer', 'admin')),
  external_subject text UNIQUE,
  disabled_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
-- One account per address, whatever its case.
CREATE UNIQUE INDEX ix_users_email_lower ON users (lower(email));
CREATE TABLE sessions (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  token_sha256 text NOT NULL UNIQUE,
  user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
  expires_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_sessions_user_id ON sessions (user_id);
CREATE TABLE api_keys (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  key_sha256 text NOT NULL UNIQUE,
  user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
  name text NOT NULL,
  last_used_at timestamptz,
  revoked_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_api_keys_user_id ON api_keys (user_id);

CREATE TABLE files (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  sha256 text NOT NULL,
  original_name text NOT NULL,
  kind text CHECK (kind IN ('pdf', 'image', 'xlsx', 'xls', 'csv')),
  size_bytes bigint NOT NULL,
  blob_prefix text NOT NULL,
  wrapped_dek bytea,
  status text NOT NULL DEFAULT 'uploaded' CHECK (status IN
    ('uploaded', 'processing', 'completed', 'completed_with_errors', 'failed', 'rejected')),
  error_code text,
  page_count integer,
  run_no integer NOT NULL DEFAULT 1,
  uploaded_by uuid REFERENCES users (id) ON DELETE SET NULL,
  deleted_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX ix_files_sha256 ON files (sha256) WHERE deleted_at IS NULL;
CREATE INDEX ix_files_uploaded_by ON files (uploaded_by);

CREATE TABLE pages (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  file_id uuid NOT NULL REFERENCES files (id) ON DELETE CASCADE,
  page_no integer NOT NULL,
  source text NOT NULL CHECK (source IN ('text_layer', 'ocr', 'sheet')),
  engine text,
  image_key text,
  width integer,
  height integer,
  lines jsonb,
  quality jsonb,
  mean_conf double precision,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (file_id, page_no)
);
CREATE TABLE documents (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  file_id uuid NOT NULL REFERENCES files (id) ON DELETE CASCADE,
  page_from integer NOT NULL,
  page_to integer NOT NULL,
  doc_type text,
  boundaries jsonb,
  status text NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending', 'processing', 'completed', 'failed')),
  error_code text,
  uncertain_split boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (page_from BETWEEN 1 AND page_to)
);
CREATE INDEX ix_documents_file_id ON documents (file_id);
CREATE TABLE extraction_runs (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  document_id uuid NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
  provider text NOT NULL,
  model text NOT NULL,
  prompt_version text NOT NULL,
  schema_version integer NOT NULL,
  raw_output jsonb,
  usage jsonb,
  status text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_extraction_runs_document_id ON extraction_runs (document_id);

CREATE TABLE invoices (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  document_id uuid NOT NULL UNIQUE REFERENCES documents (id) ON DELETE CASCADE,
  document_type text CHECK (document_type IN ('invoice', 'receipt', 'credit_note', 'other')),
  invoice_number text,
  invoice_date date,
  supplier_name text,
  customer_name text,
  subtotal numeric(18, 4),
  tax numeric(18, 4),
  total numeric(18, 4),
  currency text,
  supplier_norm text,
  number_norm text,
  field_meta jsonb NOT NULL DEFAULT '{}'::jsonb,
  review_status text NOT NULL DEFAULT 'needs_review'
    CHECK (review_status IN ('auto_approved', 'needs_review', 'approved', 'rejected')),
  needs_review boolean NOT NULL DEFAULT true,
  version integer NOT NULL DEFAULT 1,
  search_text text,
  embedding halfvec(1024),
  embedding_model text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_invoices_bm25 ON invoices USING bm25 (search_text) WITH (text_config = 'english');
CREATE INDEX ix_invoices_embedding_hnsw ON invoices USING hnsw (embedding halfvec_cosine_ops);
CREATE INDEX ix_invoices_number_trgm ON invoices USING gin (number_norm gin_trgm_ops);
CREATE INDEX ix_invoices_supplier_trgm ON invoices USING gin (supplier_norm gin_trgm_ops);
CREATE INDEX ix_invoices_invoice_date ON invoices (invoice_date);
CREATE INDEX ix_invoices_total ON invoices (total);
CREATE TABLE line_items (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  invoice_id uuid NOT NULL REFERENCES invoices (id) ON DELETE CASCADE,
  position integer NOT NULL,
  description text,
  quantity numeric(18, 4),
  unit_price numeric(18, 4),
  amount numeric(18, 4),
  meta jsonb,
  UNIQUE (invoice_id, position)
);
CREATE TABLE validation_issues (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  invoice_id uuid NOT NULL REFERENCES invoices (id) ON DELETE CASCADE,
  code text NOT NULL,
  severity text NOT NULL CHECK (severity IN ('error', 'warning', 'info')),
  field text,
  message text NOT NULL,
  details jsonb,
  resolved_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_validation_issues_invoice_id ON validation_issues (invoice_id);
-- Append-only, no foreign keys: rows outlive the invoice (and user) they name.
CREATE TABLE corrections (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  invoice_id uuid NOT NULL,
  field_path text NOT NULL,
  old_value jsonb,
  new_value jsonb,
  user_id uuid,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_corrections_invoice_id ON corrections (invoice_id);

CREATE TABLE stage_runs (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  file_id uuid NOT NULL REFERENCES files (id) ON DELETE CASCADE,
  document_id uuid REFERENCES documents (id) ON DELETE SET NULL,
  run_no integer NOT NULL,
  stage text NOT NULL CHECK (stage IN ('inspect', 'acquire', 'segment', 'extract', 'verify',
    'ground', 'repair', 'score', 'persist', 'validate', 'index')),
  stage_version text,
  status text NOT NULL CHECK (status IN ('running', 'succeeded', 'failed')),
  attempt integer NOT NULL DEFAULT 1,
  started_at timestamptz NOT NULL DEFAULT now(),
  duration_ms integer,
  error_code text,
  metrics jsonb
);
CREATE INDEX ix_stage_runs_file_id_run_no ON stage_runs (file_id, run_no);
CREATE INDEX ix_stage_runs_document_id ON stage_runs (document_id);

CREATE TABLE reconciliations (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  left_file_id uuid NOT NULL REFERENCES files (id) ON DELETE CASCADE,
  right_file_id uuid NOT NULL REFERENCES files (id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_reconciliations_left_file_id ON reconciliations (left_file_id);
CREATE INDEX ix_reconciliations_right_file_id ON reconciliations (right_file_id);
CREATE TABLE reconciliation_items (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  reconciliation_id uuid NOT NULL REFERENCES reconciliations (id) ON DELETE CASCADE,
  left_invoice_id uuid REFERENCES invoices (id) ON DELETE CASCADE,
  right_invoice_id uuid REFERENCES invoices (id) ON DELETE CASCADE,
  outcome text NOT NULL
    CHECK (outcome IN ('match', 'mismatch', 'missing_left', 'missing_right')),
  diffs jsonb
);
CREATE INDEX ix_reconciliation_items_reconciliation_id
  ON reconciliation_items (reconciliation_id);
CREATE INDEX ix_reconciliation_items_left_invoice_id ON reconciliation_items (left_invoice_id);
CREATE INDEX ix_reconciliation_items_right_invoice_id ON reconciliation_items (right_invoice_id);

-- Append-only, IDs only (spec §14).
CREATE TABLE audit_log (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  user_id uuid,
  action text NOT NULL,
  object_type text,
  object_id uuid,
  ip inet,
  at timestamptz NOT NULL DEFAULT now()
);
-- R42: smart-mode query parsing round trip; the API inserts, the worker fills result.
CREATE TABLE search_requests (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
  query text NOT NULL,
  today date NOT NULL,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'done', 'failed')),
  result jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_search_requests_user_id ON search_requests (user_id);
CREATE INDEX ix_search_requests_created_at ON search_requests (created_at);
CREATE TABLE rate_counters (
  key text NOT NULL,
  window_start timestamptz NOT NULL,
  count integer NOT NULL DEFAULT 0,
  PRIMARY KEY (key, window_start)
);
"""

# Function bodies run one per op.execute, never through _run's ";\n" splitter. They follow
# _TABLES: erase_corrections names corrections and invoices.
_SET_UPDATED_AT = """
CREATE FUNCTION set_updated_at() RETURNS trigger LANGUAGE plpgsql
  AS $$ BEGIN NEW.updated_at := now(); RETURN NEW; END $$
"""
# R36: erasure must remove corrections (they hold field values), but the app role has no
# DELETE on them. This owner-run function is the one delete path, and it only touches
# corrections whose invoice no longer exists, so a live invoice's history cannot be wiped.
_ERASE_CORRECTIONS = """
CREATE FUNCTION erase_corrections(p_invoice_ids uuid[]) RETURNS integer
  LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp
  AS $$
    WITH d AS (
      DELETE FROM public.corrections c WHERE c.invoice_id = ANY (p_invoice_ids)
        AND NOT EXISTS (SELECT 1 FROM public.invoices i WHERE i.id = c.invoice_id)
      RETURNING 1)
    SELECT count(*)::integer FROM d
  $$
"""
_FUNCTION_GRANTS = """
COMMENT ON FUNCTION erase_corrections(uuid[]) IS 'R36 erasure: deletes the corrections of the
 given invoices once those invoices are gone (no-op for live ones). Caller, in one transaction:
 capture the invoice ids, delete the documents/invoices, then call this.';
CREATE TRIGGER files_set_updated_at BEFORE UPDATE ON files
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();
REVOKE EXECUTE ON FUNCTION set_updated_at(), erase_corrections(uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION erase_corrections(uuid[]) TO docintel_app;
"""

# Default privileges (init.sql) already give docintel_app DML on the owner's new tables; the
# grant is repeated so this migration states the whole policy. No TRUNCATE, no DDL.
_GRANTS = """
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO docintel_app;
REVOKE UPDATE, DELETE ON audit_log, corrections FROM docintel_app;
REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM docintel_app;
"""

_DROP = """
DROP FUNCTION erase_corrections(uuid[]);
DROP TABLE search_requests, rate_counters, audit_log, reconciliation_items, reconciliations,
  stage_runs, corrections, validation_issues, line_items, invoices, extraction_runs, documents,
  pages, files, api_keys, sessions, users;
DROP FUNCTION set_updated_at();
"""


def _run(sql: str) -> None:
    # One statement per execute (psycopg's extended protocol takes one). Statements end in
    # ";\n"; function bodies do not go through here (see _SET_UPDATED_AT).
    for statement in sql.split(";\n"):
        if statement.strip():
            op.execute(statement)


def upgrade() -> None:
    op.execute("SET LOCAL client_min_messages = warning")  # bm25 index builds print NOTICEs
    _run(_TABLES)
    op.execute(_SET_UPDATED_AT)
    op.execute(_ERASE_CORRECTIONS)
    _run(_FUNCTION_GRANTS)
    _run(_GRANTS)


def downgrade() -> None:
    _run(_DROP)
