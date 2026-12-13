# eval: synthetic data and the evaluation harness

This folder measures the system from the outside. It generates invoices whose correct values are known exactly, downloads two public receipt datasets, uploads documents to a running stack through the public API, scores what comes back, and renders a report. It is its own uv project (`eval/pyproject.toml`) and never imports the core package; everything goes over HTTP through `client.py`.

## Status

The generator, the dataset loaders, the metrics, the report renderer and the calibration fitter are built and unit-tested. A dry run (a cost and size estimate) works without the stack.

The final held-out runs are in `eval/results/` and rendered in `docs/evaluation/REPORT.md`, with a hand-written summary from `docs/evaluation/SUMMARY.md`. `python -m eval.diagnose > docs/evaluation/DIAGNOSTICS.txt` explains the misses from the same files (grounding refusals versus model nulls, line rows lost on scans, review causes, register misses). Result files that were replaced by a re-run sit in `eval/results/superseded/` and are listed, not scored, by the report. `eval/calibration.json` was fitted from an early dev run by the old fitter and has `grounded_exact` and `arith_fail` with the wrong sign, so it must not be shipped; the pipeline's copy under `services/` is hand-set (`"fitted": false`).

## Synthetic invoices

```bash
make synth
# = uv run --project eval python -m eval.synth.generate --n 300 --seed 7 --out data/synth
```

Records are sampled with Faker in four locales (de, en_GB, en_US, fr), rendered from 18 HTML templates with Jinja2 and WeasyPrint, and written as:

| File | Content |
|---|---|
| `NNNN/truth.json` | The nine fields and line items, plus template, split, locale and flags such as discounts or an omitted field |
| `NNNN/clean.pdf` | The rendered invoice, with a text layer |
| `NNNN/scan.png`, `scan_2.png`, ... | Each page rasterised and degraded: skew up to 3 degrees, blur, JPEG compression, speckle, and an ink or photocopy layer from Augraphy when it runs |
| `register.xlsx`, `register.csv`, `register_mismatches.json` | A spreadsheet register of the same invoices with deliberate mismatches, for cross-verification |
| `streams/stream_NN.pdf`, `streams/boundaries.json` | Several invoices concatenated into one PDF, with the true page ranges, for document splitting |
| `register_test.xlsx`, `register_test.csv`, `register_test_mismatches.json`, `streams_test/` | The held-out sets for the final run: built only from the 96 test-split invoices (`uv run --project eval python -m eval.synth.generate --heldout --out data/synth`; reads the existing folders, re-renders nothing, deterministic in the seed). 29 streams of 2 to 5 invoices (96 invoices, 67 cut points); a register of 96 rows with 24 injected mismatches (8 each of `total_changed`, `row_removed`, `row_added`; 80 invoices are non-injected) |

The unsuffixed `register.*` and `streams/` mix dev and test invoices (32 dev, 8 test in the streams; 300 in the register): use them only for dev iteration. `eval.run --dataset streams|register --split test` (the default) reads the held-out sets; `--split dev` reads the mixed ones. The result file records the split and the invoice ids used, and the report labels each run.

Scale test: `uv run --project eval python -m eval.scale --out data/synth_scale` (seed 4242, fresh invoices, no scans) writes `NNNN/{clean.pdf,truth.json}`, `scale_1000.pdf` (1000 pages, 727 invoices, 726 cut points) and `scale_truth.json`. `eval.run --dataset scale` uploads that one file (timeout 3 h) and records wall time, pages per minute, status, documents and invoices produced, boundary F1, field accuracy over all truth invoices matched by page range, failures by error_code and peak worker/OCR memory (read-only `docker stats`, only when the stack runs on the harness machine; only that stack's containers, project `EVAL_COMPOSE_PROJECT`, default `docintel`).

Money is computed with `Decimal` only and written as 2-decimal strings. Dates are ISO, currencies ISO 4217. The output is deterministic for a given seed. Templates t01 to t12 form the `dev` split and t13 to t18 the `test` split, so the test documents use layouts the dev split never shows. Fonts are bundled (`synth/fonts/`, licences in `LICENSES.md`) so rendering never falls back to a host font.

## Real datasets

| Dataset | Source | Licence | Scored fields |
|---|---|---|---|
| CORD v2 | `naver-clova-ix/cord-v2` on Hugging Face | CC BY 4.0 | line items, subtotal, tax, total |
| SROIE 2019 | `rth/sroie-2019-v2` on Hugging Face | unclear, so it is downloaded by the script and never redistributed | supplier, date, total |

Both download on first use into `data/hf/` (the Hugging Face cache), and their images are written to `data/cord/<split>/` and `data/sroie/<split>/`. `data/` is git-ignored, and nothing from these datasets is committed. The loaders map each dataset's labels onto the system's field names. CORD prints Indonesian amounts such as `60.000` for sixty thousand, so its loader reads dots as thousands marks; the scorer never does. SROIE dates are day-first Malaysian dates and are converted to ISO.

## Metrics

All in `metrics.py`. Values are normalized before comparison (money as a `Decimal` without trailing zeros, dates as ISO, invoice numbers without punctuation, other text case-folded with punctuation and repeated spaces removed).

- Every field gets one outcome: `correct`, `wrong`, `hallucinated` (a value where the truth is empty), `missed` (empty where the truth has a value) or `correct_null`. Precision, recall and F1 follow from those.
- Hallucination rate is hallucinated fields divided by fields whose truth is empty.
- Line items are paired one-to-one (Hungarian algorithm): most full matches first, then most description-aligned pairs. A row is a true positive only when every scored cell is right: description similarity of at least 0.8, and quantity, unit price and amount numerically equal. A null (refused) predicted number is never right; a null truth cell (CORD often prints no quantity) is not scored. The report also gives per-column precision and recall: correct cells on description-aligned rows, over every predicted non-null cell (a value predicted where the truth cell is empty counts against precision) and over non-null truth cells. Result files written before this rule carry no `scorer` stamp and are reported as LEGACY.
- Confidence quality: expected calibration error (10 bins) and the risk-coverage curve.
- Document splitting: boundary precision, recall and F1, where a boundary is the first page of every document after the first.
- Reconciliation: accuracy against the injected register mismatches. The API names reconciliation items by invoice id; the client maps ids to invoice numbers through both files' invoice lists and stores every raw item in the result.
- 95% confidence intervals by bootstrap over documents (1000 resamples, fixed seed).
- Timing per document and per page (cold and warm separated) and cost per document.

A document the system failed on stays in the denominator. Failures count against the score; they are never dropped.

## Running an evaluation

One-time setup against the dev stack (`docker compose`, project `docintel`, address `https://localhost:8443` through Caddy):

```bash
make eval-ca     # copies Caddy's internal root CA to secrets/caddy-root.crt (gitignored); the harness trusts only this file
make eval-user   # creates the dedicated admin eval@docintel.local, password generated into secrets/eval-password
# = docker compose exec -T api python -m docintel.cli create-user --email eval@docintel.local --role admin   (prompts for the password)
export EVAL_CA_BUNDLE=$PWD/secrets/caddy-root.crt EVAL_EMAIL=eval@docintel.local EVAL_PASSWORD=$(cat secrets/eval-password)
# EVAL_BASE_URL defaults to https://localhost:8443; TLS verification is never switched off
```

The admin role is needed for `GET /api/v1/config` and `DELETE /api/v1/files/{id}`. Cookie sessions send an `Origin` header on unsafe methods; the client does this.

```bash
uv run --project eval python -m eval.run --dataset synth --split test --provider local --dry-run
uv run --project eval python -m eval.run --dataset synth --split test --provider local --limit 20
make eval          # synth, synth_scan, cord, sroie, streams, register on the test split
make report        # renders docs/evaluation/REPORT.md from eval/results/*.json
# method, datasets and metrics: docs/evaluation/METHOD.md; hardware: docs/evaluation/HARDWARE.md
```

Plumbing check against a stack without `/config` (an older build): add `--skip-config-check --out-dir /tmp/evalprep`. It is refused together with an ablation and the result records `config_checked: false`. A dry run on 2026-12-13 against such a build, 5 synthetic test documents, got each file to `completed` in 2.7 to 2.9 s server time and 0 invoices back; `DELETE /files/{id}` answered 405 on that build, so the 5 ids were logged in `cleanup_failed_file_ids`. Those files stay in that stack, and the same bytes will upload as `duplicate_of` (counted as INVALID by the report), so delete them first.

`--concurrency N` (default 6) keeps N samples in flight. The report keeps throughput (documents per minute at concurrency N) and latency apart. Latency is labelled "unloaded" only at concurrency 1; otherwise it includes queueing behind the other files. The first N documents start together and are all counted as cold. For per-document latency, run a separate `--concurrency 1` pass, for example `--concurrency 1 --limit 20`. The client stops each document's clock when it sees the terminal status. The GETs that read the results back afterwards are recorded separately as `readback_s`, so they never inflate the latency.

Before uploading, `eval.run` lists the live files (`GET /files`) and aborts with their ids if any may hold the bytes of a file it will upload. Such a file would come back as `duplicate_of`, owned by someone else, and the report would mark the run INVALID. The API exposes no `sha256` or owner yet, so an equal `size_bytes` counts as a possible collision; `sha256` is used when the API returns it. `--fresh` refuses to start unless the stack holds no live file at all. Merged scan PDFs are built fresh on every run, so they cannot collide. The synthetic PDFs are not byte-identical across regenerations (WeasyPrint timestamps).

`--dry-run` estimates documents, pages, tokens and cost without the system. Each real run writes `eval/results/<run_id>.json` with every per-document record, the live configuration and the arm (what the live config changes from the local baseline). The files it uploaded are deleted at the end unless `--keep-files` is given; kept ids are recorded as `kept_file_ids`. Every document record keeps the evidence needed to diagnose it after cleanup under `evidence`:

- every invoice of the file, with its whole `field_meta` (confidence, signals, rejected, notes, evidence), line items with their `meta`, and issues;
- the file's documents (boundaries) and stages;
- the page engines.

HTTP errors stop the run; they are never scored as `eval_timeout`. A 401 on any request (GETs, upload, cleanup) triggers one re-login and one retry.

Test-split sizes: CORD 100, SROIE 347 (both load offline from `data/hf/`; set `HF_HUB_OFFLINE=1`), synthetic 96 test documents (of 300 generated; the other 204 are the dev split) plus 96 for `synth_scan`.

`--provider claude` spends money, so it refuses to run unless `EVAL_ALLOW_PAID=1` is set. Check the dry-run estimate first.

### Ablations

Ablations are not per-request switches. `eval/ablate.sh` restarts only the worker with an env override (`eval/compose.ablation.yaml`, `docker compose up -d --no-deps worker`). It waits for `/healthz`, checks the variable inside the container, then polls `GET /config` until it shows the expected values. It also requires `/config`'s `worker_settings_updated_at` (core round CE1; refused when absent) to be newer than the worker container's start. If either check fails, it exits non-zero and runs nothing. Otherwise it runs `eval.run` with `--ablation` and `--label` and restores the worker without the override. It recreates the worker with the compose files the running stack was started with (read from the worker container's `com.docker.compose.project.config_files` and `working_dir` labels), so a GPU or private stack stays one. `GPU=1` matters only when no worker container is running, as the fallback (`compose.yaml` plus `compose.gpu.yaml`). After the restore it reads `/config` again and exits non-zero with an error if the provider differs from the one it had before the run. `eval.run` itself refuses to start when `/config` disagrees, names the run by its arm, and the report labels every run from its recorded live config. The image default depends on the provider (core `config.py`: `ocr_pages` for local, `always` otherwise), so a cloud baseline runs as `--ablation none` with `always`, and `text_image` is refused there as a no-op. See `eval/ablations.md` for the table and caveats.

```bash
make eval-ablate-check ABL=no_second_reader   # prove the switch only, then restore
make eval-ablate ABL=no_second_reader LIMIT=20   # one ablation: restart, check, run, restore (same compose files as the running stack)
GPU=1 make eval-ablate ABL=none                  # only if the worker is not running, so there are no labels to read
DATASET=synth_scan make eval-ablate ABL=text_only  # text_only only on image datasets: on born-digital PDFs it is a no-op and eval.run refuses it
```

Calibration: `make calibrate` runs the synthetic dev split and fits a logistic regression on the confidence signals the pipeline recorded per field, writing `services/core/src/docintel/pipeline/calibration.json`. The coefficients in that file today are hand-set (`"fitted": false`). `eval.calibrate` reads only result files that are complete, config-checked, synthetic dev, in the baseline arm, free of duplicate documents, and of the newest file's `config.build_id` (core round CE1; files without one are skipped); it lists every file it skips. `--cv K` chooses the regularisation by K-fold cross-validation grouped by sample id and prints the out-of-fold ECE. synth and synth_scan share ids, so both copies of an invoice fall in the same fold. It refuses when there are fewer documents than folds. It refuses to write a fit with `grounded_exact < 0`, `disagree > 0` or `arith_fail > 0`. It writes `ocr_conf_neutral`, the mean `ocr_conf` of OCR-sourced rows. The worker reads the file from inside its image, so after `make calibrate`, rebuild the core image and recreate the worker. `eval.run` refuses to start while the checkout's `fitted` differs from the worker's `/config` `calibration_fitted`, and the report prints `calibration_fitted` as `/config` reported it for each run.

### GPU mode

`docker compose -f compose.yaml -f compose.gpu.yaml up -d --no-deps vllm-llm` serves Qwen3.5-9B (FP8, 0.85 of the GPU). On 2026-12-13 it failed to start as shipped: the `/tmp` tmpfs in `compose.gpu.yaml` is mounted `noexec` by default and Triton cannot load `cuda_utils.so` ("failed to map segment from shared object"). With `tmpfs: ["/tmp:size=4g,exec"]` it became healthy in about 100 s, used 19.2 GB, and answered an extraction-sized request in 0.4 s.

## Honesty rules

- Every table in the report is computed by `report.py` from the result files. The only hand-written part is the summary from `docs/evaluation/SUMMARY.md`, which must quote those tables or `DIAGNOSTICS.txt`.
- Synthetic and real datasets get separate sections and are never pooled into one number.
- Every table states its denominator.
- The test split is never used for tuning. Calibration and prompt work use the dev split only.
- Failed documents stay in every denominator.

## Tests

```bash
cd eval && env -u PYTHONPATH uv run pytest -q
```

The tests cover the generator (determinism, arithmetic, split separation, an omitted field really absent from the PDF), the loaders, the metrics, the run, report and calibration code against a fake API, and `ablate.sh` with `docker`, `curl` and `uv` stubbed. The loader tests feed in-memory records instead of downloading. None of the tests need the stack or a network.
