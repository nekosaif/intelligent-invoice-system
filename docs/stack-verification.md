# Stack verification (plan Task 1, Step 1)

Checked 2026-12-13 against primary sources (PyPI JSON API, GitHub releases/tags, Hugging Face
model API and model cards, Docker registries), then exercised with throwaway probes on this
machine (RTX 4090 24 GB, Docker 29.8.0, Compose v5.5.1). Probe scripts lived in `/tmp/t1probe`
and were deleted with their containers; the commands and outputs that matter are below.

## Verdicts

| # | Item | Verdict |
|---|---|---|
| 1 | PostgreSQL 18.7 + pgvector 1.0.0 + pg_textsearch 1.6.1 + pg_trgm | **PASS** |
| 2 | DBOS Transact Python 3.7.0: workflow, steps, queue limits, fan-out/fan-in, `kill -9` recovery | **PASS** (API differs from plan: see below) |
| 3 | SeaweedFS 4.57 S3 SSE-C | **PASS** |
| 4 | GPU: Qwen3.5-9B + PaddleOCR-VL-1.8 + Qwen3-Embedding-0.6B resident together | **Fits only with FP8 - ruling requested.** BF16 Qwen fails at 0.62; no official FP8 repo; fits with vLLM online FP8 at 32k context under a spec-shaped load (peak 18.7 GB). Reader ran on upstream vLLM, not the card's image; boxes come back via the card's `Spotting:` prompt; the card's layout pipeline was not run or measured |
| 5 | Versions | **PASS**; all Python pins resolve together on CPython 3.13 |

## Stack table (pinned)

| Component | Pinned version | Primary source | Licence |
|---|---|---|---|
| PostgreSQL | `postgres:18.7-trixie@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328` (Task 28; was `18.7-bookworm@sha256:e742a266…`, whose Debian 12 packages carry unfixed CRITICAL CVEs, docs/security.md) | https://hub.docker.com/_/postgres (tags API) | PostgreSQL |
| pgvector | `v1.0.0` (released 2026-12-08) | https://github.com/pgvector/pgvector/tags, https://github.com/pgvector/pgvector/blob/master/CHANGELOG.md | PostgreSQL |
| pg_textsearch | `v1.6.1` (2026-12-05) | https://github.com/timescale/pg_textsearch/releases/tag/v1.6.1, README (build, `shared_preload_libraries`) | PostgreSQL |
| pg_trgm | 1.6 (contrib, ships with PG 18.7) | image | PostgreSQL |
| SeaweedFS | `chrislusf/seaweedfs:4.57@sha256:ac75168c58bd25cb9a01ae7e41647373c53a20894ed5696f3aa2d17f12a29e6f` (release 4.57, 2026-12-07) | https://github.com/seaweedfs/seaweedfs/releases/tag/4.57 | Apache-2.0 |
| Caddy | `caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0` (v2.11.9, 2026-11-05) | https://github.com/caddyserver/caddy/releases/tag/v2.11.9 | Apache-2.0 |
| Python base (core, parser, ocr) | `python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7` (Task 28; was `3.13-slim-bookworm@sha256:f0fa218d…`) | https://hub.docker.com/_/python | PSF |
| Node base (web) | `node:24-alpine@sha256:0b019592717d952c939500c73f855a8441f7b6d0b9ad4b4cdcaf086c7de477c4` | https://hub.docker.com/_/node | MIT |
| Scanners (`make scan`, `make sbom`) | `aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36`, `anchore/syft:v1.57.2@sha256:e97e20b6e6d1699c60296b66ab337941724f9bd06ac279d893eda89601fc4b2a` | https://github.com/aquasecurity/trivy/releases, https://github.com/anchore/syft/releases | Apache-2.0 |
| uv | `ghcr.io/astral-sh/uv:0.12.23@sha256:61d393e44e249f2e4b526b6c7ddcecce245946826e608e11c93ad4f5bba55b21` | https://github.com/astral-sh/uv/pkgs/container/uv | MIT/Apache-2.0 |
| vLLM | `vllm/vllm-openai:v0.35.0@sha256:626d4b152473e627bf5e90e91e4e37a654e9e3701c27926e89acec55a6cc3c56` (2026-12-08) | https://github.com/vllm-project/vllm/releases/tag/v0.35.0 | Apache-2.0 |
| TEI (GPU, Ada) | `ghcr.io/huggingface/text-embeddings-inference:89-1.10.1@sha256:03ac3b0267c70c205532c74123a2b5c88c2c5560807884f4642e5b433bf4147a` | https://github.com/huggingface/text-embeddings-inference/releases/tag/v1.10.1 (2026-12-02) | Apache-2.0 |
| TEI (CPU) | `ghcr.io/huggingface/text-embeddings-inference:cpu-1.10.1@sha256:65757d88b73e0a897d63716e4069116e90789b3dd7524dab420133f175e3718f` (digest only, not run) | same | Apache-2.0 |
| Reader model | `PaddlePaddle/PaddleOCR-VL-1.8` HF rev `104b2c073daf3dd0fa96d2f1eca46c5002f0e6f5`; served from the card's checkpoint tarball `https://paddle-model-ecology.bj.bcebos.com/paddlex/official_inference_model/paddle3.0.0/PaddleOCR-VL-1.8_infer.tar` | https://huggingface.co/PaddlePaddle/PaddleOCR-VL-1.8 (card: serving + Transformers prompts) | Apache-2.0 |
| Local LLM | `Qwen/Qwen3.5-9B` HF rev `c202236235762e1c871ad0ccb60c8ee5ba337b9a` (19.33 GB BF16 on disk) | https://huggingface.co/Qwen/Qwen3.5-9B (card: vLLM serve, `enable_thinking`) | Apache-2.0 |
| Embeddings | `Qwen/Qwen3-Embedding-0.6B` HF rev `97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3`, 1024 dims | https://huggingface.co/Qwen/Qwen3-Embedding-0.6B | Apache-2.0 |
| FastAPI | 0.168.0 | https://pypi.org/pypi/fastapi/json (same JSON API for every PyPI row) | MIT |
| Pydantic / pydantic-settings | 2.14.4 / 2.16.4 | PyPI | MIT |
| SQLAlchemy | 2.1.10 | PyPI | MIT |
| psycopg (+binary) | 3.3.10 | PyPI | **LGPL-3.0-only** (see concerns) |
| Alembic | 1.20.1 | PyPI | MIT |
| DBOS Transact | `dbos` 3.7.0 (2026-11-24) | https://pypi.org/project/dbos/3.7.0/, https://github.com/dbos-inc/dbos-transact-py/releases/tag/3.7.0 | MIT |
| anthropic SDK | 2.20.0 | PyPI | Apache-2.0 |
| Pillow | 13.0.0 (meets >= 13.0.0) | PyPI | MIT-CMU |
| pypdfium2 | 5.15.2 | PyPI | BSD-3-Clause / Apache-2.0 |
| python-calamine | 0.10.0 | PyPI | MIT |
| RapidOCR | 3.10.1 (2026-12-08); ships PP-OCRv6 det/rec as its default (`config.yaml`: `ocr_version: "PP-OCRv6"`; `default_models.yaml`: `multi_PP-OCRv6_{det,rec}_{tiny,small,medium}`) | https://github.com/RapidAI/RapidOCR/blob/v3.10.1/python/rapidocr/default_models.yaml and `config.yaml` | Apache-2.0 |
| uvicorn | 0.56.0 | PyPI | BSD-3-Clause |
| httpx2 (test client) | 2.18.1 (Starlette deprecates `httpx` for TestClient) | PyPI | BSD-3-Clause |
| boto3 | 1.44.23 | PyPI | Apache-2.0 |
| pytest / ruff / mypy | 9.2.0 / 0.17.7 / 2.4.1 | PyPI | MIT |
| Next.js | 16.5.1 (current major: 16) | https://registry.npmjs.org/next/latest, https://github.com/vercel/next.js/releases/tag/v16.5.1 (2026-12-10) | MIT |

Joint resolution: a throwaway uv project on CPython 3.13 with fastapi, pydantic, pydantic-settings,
sqlalchemy, psycopg[binary], alembic, dbos, anthropic, pillow, pypdfium2, python-calamine,
rapidocr, uvicorn, httpx, boto3 at the pins above resolved in one lock (60 packages).

## 1. PostgreSQL 18 + pgvector + pg_textsearch (PASS)

Built `infra/postgres/Dockerfile` (multi-stage: compile both extensions from their release
tarballs against `postgresql-server-dev-18`, `OPTFLAGS=""` for portable pgvector; copy into a
clean `postgres:18.7-bookworm`; `shared_preload_libraries=pg_textsearch`). Image facts:
`PGDATA=/var/lib/postgresql/18/docker`, declared volume `/var/lib/postgresql` (PG 18 layout: mount
the volume at `/var/lib/postgresql`, not `.../data`).

Result of `SELECT extname, extversion FROM pg_extension`: `pg_textsearch 1.6.1`, `pg_trgm 1.6`,
`vector 1.0.0`. `SHOW shared_preload_libraries` = `pg_textsearch`. `SELECT uuidv7()` works
natively (PG 18).

DDL and queries that worked (copy these):

```sql
CREATE EXTENSION vector; CREATE EXTENSION pg_textsearch; CREATE EXTENSION pg_trgm;

CREATE TABLE probe_chunks (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  body text NOT NULL,
  embedding halfvec(1024)
);
CREATE INDEX probe_chunks_bm25 ON probe_chunks USING bm25 (body) WITH (text_config = 'english');
CREATE INDEX probe_chunks_hnsw ON probe_chunks USING hnsw (embedding halfvec_cosine_ops);
CREATE INDEX probe_chunks_trgm ON probe_chunks USING gin (body gin_trgm_ops);

-- BM25: <@> returns NEGATIVE scores; ascending order = best first.
SELECT body, body <@> to_bm25query('acme invoice', 'probe_chunks_bm25') AS score
FROM probe_chunks
ORDER BY body <@> to_bm25query('acme invoice', 'probe_chunks_bm25') LIMIT 2;
--   'Acme invoice for consulting services, ...' | -1.037
--   'Invoice INV-001 from Acme GmbH ...'        | -0.860
-- plan: Index Scan using probe_chunks_bm25, Order By: (body <@> 'probe_chunks_bm25:acme invoice'::bm25query)

-- Vector (cosine distance):
SELECT body, embedding <=> $1 AS dist FROM probe_chunks ORDER BY embedding <=> $1 LIMIT 2;
-- plan (enable_seqscan=off): Index Scan using probe_chunks_hnsw, Order By: (embedding <=> ...)
```

Notes: `CREATE INDEX ... USING bm25` prints four `NOTICE` lines (build started/completed,
text config, k1/b); set `client_min_messages = warning` in migrations to keep output clean.
`body <@> 'query'` without `to_bm25query` also works when exactly one BM25 index covers the column.
**Unverified:** the README says Boolean filtering uses `body @@ to_tsquery('english', ...)`
through the same index; the probe did not run it or look at its plan. Check before relying on it.

`init.sql` (runs once on first start, through psql) creates the three extensions and the roles
`docintel_owner` (owns database and schema `public`) and `docintel_app` (CONNECT, TEMPORARY,
USAGE on `public`, default DML privileges on the owner's future tables and sequences). Role
passwords are read from Docker secrets with psql's backtick `\set pw \`cat /run/secrets/...\``,
so no password is in any committed file; they are bound at initdb time only. CONNECT on
`postgres` and `template1` is revoked from PUBLIC (`has_database_privilege('docintel_app', ...)`:
docintel t, docintel_dbos t, postgres f, template1 f). Verified `docintel_app` logs in over TCP.

The extension tarballs are pinned by SHA-256 in `infra/postgres/Dockerfile` (`sha256sum -c`
before `tar`): pgvector v1.0.0 `4c51677b5620bce4544f06b34e354805ce05662be58927ae6119ce54c4d15952`
(tag commit `5ffa949c`), pg_textsearch v1.6.1
`ab8d12cf67ae5b838deed415b2e3a1fd2fae8e627d2ef4dcdf43d6be3f5445b3` (tag commit `857aa8e7`).
Each hash was computed twice from the GitHub archive URL. A `--no-cache` rebuild passed; a build
with a wrong `PGVECTOR_SHA256` failed at the `sha256sum -c` step.

## 2. DBOS Transact Python 3.7.0 (PASS, API note)

Probe: workflow `doc_wf` → step `prepare` → enqueues 6 child workflows `page_wf` (each one step
`read_page`, 1 s) on a queue with `worker_concurrency=2` and `limiter={"limit": 4, "period": 1.0}`
→ waits on every handle (fan-in) → step `finish`. Each step execution appends a line to a file
outside the database, so re-execution is visible.

Run 1 was `kill -9`ed after 6 s; the file then held `prepare` and `read_page` 1-4. Run 2 (same
code, same `application_version`) only called `DBOS.launch()` and `DBOS.retrieve_workflow("doc-1")
.get_result()`. Final file: `prepare`, pages 1-6, `finish` — **no duplicates**; result 210 (correct).
`dbos.workflow_status` timestamps show pages completing in pairs (concurrency 2 honoured).
That run could not exercise the limiter (2 concurrent 1 s steps never reach 4/s), so a second
probe used a queue with only `limiter={"limit": 2, "period": 2.0}` and 8 instant children: child
start offsets were `[2.0, 2.0, 4.02, 4.02, 7.04, 7.04, 9.08, 9.08]` s, i.e. 2 per 2 s window. The
rate limiter throttles as documented (this is what `LLM_RPM` will use).

Exact API confirmed with `inspect.signature` on 3.7.0:

```python
from dbos import DBOS, DBOSConfig, Queue, SetWorkflowID

@DBOS.workflow()            # (name=None, max_recovery_attempts=100, ...)
@DBOS.step()                # (name=None, retries_allowed=False, interval_seconds=1.0,
                            #  max_attempts=3, backoff_rate=2.0, should_retry=None, timeout_seconds=None)

config: DBOSConfig = {"name": "...", "system_database_url": "postgresql://...",
                      "application_version": "...", "executor_id": "..."}
DBOS(config=config)
DBOS.launch()                                       # recovers this executor's pending workflows
q = DBOS.register_queue("pages", worker_concurrency=2, limiter={"limit": 4, "period": 1.0})
q = DBOS.retrieve_queue("pages")                    # lookup inside workflows
with SetWorkflowID("doc-1"):
    handle = DBOS.start_workflow(doc_wf, "doc-1")   # or q.enqueue(fn, *args)
handle.get_result(); DBOS.retrieve_workflow("doc-1").get_result()
```

**Differences from the plan's wording:**
- `Queue("name", ...)` can no longer be constructed directly in 3.7.0: it raises
  `DBOSException: Queue objects cannot be constructed directly. Declare a queue with
  DBOS.register_queue(name, ...) and look one up with DBOS.retrieve_queue(name).`
  `Queue` remains importable as the type.
- `DBOS.register_queue` before `DBOS.launch()` fails ("System database accessed before DBOS was
  launched"); call it right after `launch()`. Queued children left pending by the crash were
  dequeued once the queue was registered again.
- `register_queue` parameters: `worker_concurrency`, `global_concurrency`, `concurrency`,
  `limiter`, `partition_*`, `polling_interval_sec`, `on_conflict`.

System database: given `system_database_url=.../docintel_dbos_sys`, DBOS **created that database
itself** (the probe connected as superuser) and put 14 tables in schema `dbos`.

**Ruling R22, now in `init.sql`:** the system database is **`docintel_dbos`**, owned by
`docintel_owner`, with schema `dbos` owned by `docintel_owner`. `docintel_app` gets CONNECT and
TEMPORARY, USAGE on `dbos`, and default privileges on the owner's future objects in `dbos`:
SELECT/INSERT/UPDATE/DELETE on tables, USAGE/SELECT/UPDATE on sequences, EXECUTE on functions.
Verified on the real stack:
- `dbos migrate -s postgresql://docintel_owner:…@db/docintel_dbos` (as the owner) applied the
  migrations; 14 tables in `dbos`, all owned by `docintel_owner`.
- A workflow with one step plus a child workflow enqueued on a registered queue, run as
  `docintel_app` with `"run_migrations": False`, returned the right result (84).
- DBOS's own `--print-user-role` suggests `GRANT ALL`; DML + sequences + EXECUTE was enough for
  the workflow, step, queue and child-workflow paths. Task 9 runs `dbos migrate` as the owner
  (`make migrate`) and the worker with `run_migrations=False`.
`application_version` was pinned in the probe so the restart matched the crashed run; leaving it
to DBOS's default derivation was not tested.

## 3. SeaweedFS S3 SSE-C (PASS)

`chrislusf/seaweedfs:4.57`. The first probe used `weed mini`; the stack now runs (fix round 1,
ruling R23) `weed server` as in `compose.yaml`:

```
weed server -dir=/data -ip=127.0.0.1 -ip.bind=127.0.0.1 -master.volumeSizeLimitMB=1024
  -volume.max=0 -filer -s3 -s3.ip.bind=0.0.0.0 -s3.config=/run/secrets/s3_config
  -s3.iam=false -s3.port.iceberg=0 -s3.port.lance=0
```

with `--user 1000:1000`, read-only root, tmpfs `/tmp`, `cap_drop: ALL`, `no-new-privileges`, and
`/etc/seaweedfs/security.toml` mounted as a Docker secret (written by `make secrets`) holding four
random keys: `[jwt.signing]` and `[jwt.signing.read]` (volume writes/reads), `[jwt.filer_signing]`
and `[jwt.filer_signing.read]` (filer writes/reads). The image's `/data` is owned by uid 1000
(`seaweed`), so a named volume works without the root entrypoint's `chown`. The app's S3
identity has `Read, Write, List, Tagging` (no `Admin`); `make up`/`up-test` create the bucket
with `weed shell` (`s3.bucket.create -name docintel`) inside the blob container.

Listening sockets in the blob container: `127.0.0.1` for master 9333/19333, volume 8080/18080,
filer 8888/18888; all interfaces only for S3 HTTP 8333 and S3 gRPC 18333. The S3 gRPC service is
the IAM cache (`PutIdentity`, `PutPolicy`, ...); in 4.57 every call checks a bearer token signed
with `jwt.filer_signing.key` once that key is set (`weed/s3api/s3api_server_grpc.go`,
`checkAdminAuth`), so it is closed too.

Proof from a throwaway `curlimages/curl:8.11.1` container on `docintel_data`:

| Request | Result |
|---|---|
| `POST http://blob:8888/buckets/docintel/raw.txt` (filer), also 9333, 8080, 18888, 19333 | connection refused (curl exit 7) |
| S3 `PUT /docintel/smoke/obj.txt` with `--aws-sigv4` and the app credentials | 200; `GET` 200 returns the bytes; `DELETE` 204 |
| S3 `GET` without credentials | 403 |
| S3 `PUT /otherbucket` (CreateBucket) with the app credentials | 403 |

And from inside the blob container (loopback, so the JWT layer is what refuses):

| Request | Result |
|---|---|
| filer `POST 127.0.0.1:8888/buckets/docintel/raw.txt`, no JWT | 401, log `{"error":"wrong jwt"}` |
| filer `GET 127.0.0.1:8888/buckets/docintel/`, no JWT | 401 |
| volume `POST 127.0.0.1:8080/<fid from /dir/assign>`, no JWT | 401 |

boto3 1.44.23, path-style addressing, plain HTTP (SeaweedFS did **not** demand TLS for SSE-C).
First run against `weed mini`, re-run against the hardened `weed server` (same results, and
`create_bucket` → `AccessDenied`):

| Operation | Result |
|---|---|
| `put_object(..., SSECustomerAlgorithm="AES256", SSECustomerKey=<32 random bytes>)` then `get_object` with same key | bytes identical |
| `get_object` with a different 32-byte key | `AccessDenied` 403 |
| `get_object` with no key | `InvalidArgument` 400 |
| `head_object` with key | `SSECustomerAlgorithm: AES256` |
| `grep` for the plaintext under `/data` | 0 files |
| anonymous `GET /` with an `s3.config` identity set | `AccessDenied` 403 |
| `GET /healthz` (no auth) | 200 (used by `/api/v1/readyz`) |

RustFS (runner-up) was not needed.

## 4. GPU: three model servers resident together (PASS with FP8)

At probe time the other user's ~2 GB process had exited (baseline 115 MiB), so the numbers below
are this stack alone; add ~2 GB when it runs. Total 24,564 MiB.

| Server | Command (essentials) | Weights | KV cache | Process memory |
|---|---|---|---|---|
| LLM, BF16 (FAIL) | `vllm/vllm-openai:v0.35.0 Qwen/Qwen3.5-9B --max-model-len 16384 --gpu-memory-utilization 0.62` | 17.57 GiB | **-5.11 GiB** → `ValueError: No available memory for the cache blocks` | - |
| LLM, FP8 (PASS; use 32768, see load test) | `... Qwen/Qwen3.5-9B --served-model-name Qwen/Qwen3.5-9B --quantization fp8 --max-model-len 16384 --max-num-seqs 16 --gpu-memory-utilization 0.62 --reasoning-parser qwen3 --limit-mm-per-prompt '{"image":8,"video":0}'` | 10.72 GiB | 1.69 GiB = 38,804 tokens (2.37 × 16k requests) | 13,564 MiB |
| Reader (PASS) | `vllm/vllm-openai:v0.35.0 /model --served-model-name PaddleOCR-VL-1.8-0.9B --max-model-len 8192 --max-num-batched-tokens 8192 --no-enable-prefix-caching --mm-processor-cache-gb 0 --max-num-seqs 16 --gpu-memory-utilization 0.15` (`/model` = card tarball, read-only) | 1.7 GiB | 0.52 GiB = 26,624 tokens | 2,862 MiB |
| Embeddings (PASS) | `text-embeddings-inference:89-1.10.1 --model-id Qwen/Qwen3-Embedding-0.6B --dtype float16 --max-batch-tokens 8192` | - | - | 1,588 MiB |
| **All three** | | | | **18,148 MiB idle, 18,266 MiB under concurrent load** |

Other failures on the way, each recorded so later tasks skip them:
- FP8 at 0.62 with default `max_num_seqs` (256): `max_num_seqs (256) exceeds available Mamba cache
  blocks (82)` (Qwen3.5 is a hybrid model). `--max-num-seqs 16` fixes it.
- Reader with the card's `--trust-remote-code` on vLLM 0.35.0: `AttributeError: 'PaddleOCRVLConfig'
  object has no attribute 'text_config'`. Without it vLLM uses its built-in
  `PaddleOCRVLForConditionalGeneration` and works.
- Reader at 0.15 with the card's `--max-num-batched-tokens 16384` (max-model-len default or 16384):
  KV -0.9 GiB. 8192 fits.

Functional checks while all three were resident (3 concurrent small requests each, all succeeded):
- **Qwen3.5-9B structured output, thinking off**: `/v1/chat/completions` with
  `"chat_template_kwargs": {"enable_thinking": false}` and
  `"response_format": {"type": "json_schema", "json_schema": {"name": "invoice", "strict": true, "schema": ...}}`
  where the schema nests an object (`supplier{name, vat_id}`) and an array of objects
  (`line_items[{description, amount, source_lines[]}]`), plus one image part. Output parsed as JSON
  with exactly the schema's keys; `reasoning` null, `reasoning_tokens` 0.
- **PaddleOCR-VL-1.8**: image + prompt `"OCR:"` on a rendered two-line PNG returned
  `Invoice No INV-2026-0042` / `Total due: 1.234,56 EUR` exactly.
- **TEI**: `POST /embed` returns 1024-dim vectors with L2 norm 1.0 (matches `halfvec(1024)`).

Deviations to rule on (not silently adopted as final):
1. **Qwen3.5-9B needs FP8.** Spec §4 already assumes "~10 GB at FP8"; there is no official
   `Qwen/Qwen3.5-9B-FP8` repo (HF returns not-found), so the probe used vLLM online quantization
   (`--quantization fp8`) of the official BF16 weights. Measured 10.72 GiB. A pre-quantized
   third-party checkpoint (`RedHatAI/Qwen3.5-9B-FP8-dynamic`) exists but was not tried.
2. **Reader server image.** The card's server image
   `ccr-2vdh3abv-pub.cnc.bj.baidubce.com/paddlepaddle/paddleocr-genai-vllm-server:paddleocr3.8-nvidia-gpu-vllm0.19.0`
   (digest `sha256:240e9540de04965be1ea43b563972e46e547cf410420f897e522ada8aa86c863`, 9.7 GB
   compressed) was not pulled: free disk fell to 26 GB during the pulls. The same checkpoint ran
   on the upstream `vllm/vllm-openai:v0.35.0` image already needed for the LLM, with the card's
   flags minus `--trust-remote-code`. One image for both vLLM servers.
3. **Layout model not in the fit number.** The card's page-level pipeline (`PaddleOCRVL(pipeline_version="v1.8")`)
   runs a layout-detection model in PaddlePaddle in front of the VLM; the block boxes and reading
   order come from it. Only the VLM server was measured. Task 8 must place the layout model (CPU,
   or in the ~4 GB of headroom left).

### Spec-shaped load (second pass)

Re-run with the reader loaded from the HF repo snapshot (`PaddlePaddle/PaddleOCR-VL-1.8` rev
`104b2c07...`, same serve flags; works identically to the tarball) and a request shaped like
spec §18's worst case: 6 pages × 60 numbered lines of text + 8 page images (A4 at 150 dpi,
1240×1754 PNG) + the nested json_schema, `max_tokens` 2500.

- **Prompt size: 28,213 tokens.** `--max-model-len 16384` rejects it (`Input length (28213)
  exceeds model's maximum context length (16384)`). With **`--max-model-len 32768`** (same 0.62,
  `--max-num-seqs 16`): KV cache 44,683 tokens, so **1.36 such requests at a time**; the `llm`
  queue concurrency must stay at 1–2 for full-size calls. Fewer images or lower DPI raise this.
- Single call: 28,213 prompt + 861 completion tokens, valid JSON with 20 items, 15.9 s.
- 3 concurrent calls with OCR and embedding traffic at the same time: all served, no preemptions;
  1 of 3 stopped `finish_reason=stop` with valid JSON, 2 of 3 hit `max_tokens` (`length`) with
  truncated JSON (one padded with 162 newlines). This is generation behaviour, not memory: Task 10
  must set sampling (temperature), size `max_tokens`, and control whitespace in guided JSON.
- **Peak GPU memory sampled every 0.5 s across the load: 18,728 MiB** (idle 18,132-18,248).
  vLLM reported "Torch may reserve up to 16.06 GiB" for the LLM; observed peak stayed far below.
- **Cap-based worst case:** (0.62 + 0.15) × 24,564 MiB = 18,914 MiB, + TEI 1,588 MiB + the other
  user's process ~2,087 MiB = **~22,589 MiB of 24,564 MiB** (about 2 GB spare). The reader's layout
  model is not placed yet (see below).

### Reader boxes

Card prompts (Transformers section of the model card): `OCR:`, `Table Recognition:`,
`Formula Recognition:`, `Chart Recognition:`, `Spotting:`, `Seal Recognition:`; for `Spotting`
the card upscales images under 1500 px ×2 and allows up to 2048×28×28 pixels. Through vLLM:
- `OCR:` returns text only: `'Invoice No INV-2026-0042\n\nTotal due: 1.234,56 EUR'`.
- `Spotting:` returns text with **quadrilateral location tokens** per line:
  `'Invoice No INV-2026-0042<|LOC_47|><|LOC_163|><|LOC_429|><|LOC_163|><|LOC_429|><|LOC_255|><|LOC_47|><|LOC_255|>\n...'`
  - 4 (x, y) points on a 0-1000 grid (on the 1240×400 test image, x 47→58 px, y 163→65 px,
    matching the drawn text at (60, 60)). So line-level boxes are available from the VLM server
    alone; Task 8 parses these tokens.

Budget with the other user's process, measured: 18.7 + ~2.1 = ~20.8 GB of 24.0 GB.

## 5. CPU reader: RapidOCR 3.10.1 (PASS)

`RapidOCR()` with defaults on the same PNG loaded `PP-OCRv6_det_small.onnx`,
`ch_ppocr_mobile_v2.0_cls_mobile.onnx`, `PP-OCRv6_rec_small.onnx` and returned both lines with
score 0.997 and quadrilateral boxes.
