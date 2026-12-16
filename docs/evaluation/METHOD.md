# Evaluation method

This page says how the numbers in [REPORT.md](REPORT.md) are produced. Every figure in the report is computed by `eval/report.py` from the per-document records in `eval/results/*.json`. The few run facts quoted on this page (concurrency, calibration status, rerun spread) were copied from those files after the final runs. Machine details are in [HARDWARE.md](HARDWARE.md).

## 1. What is measured

The harness in `eval/` is a separate uv project. It never imports the core package. It logs in to a running stack over HTTPS, uploads each document through the public API, waits for a terminal status, reads the extracted invoices back, and scores them against known truth. Only the first invoice returned for a document is scored, so a file that holds several invoices is judged on the first one (see section 6).

## 2. Datasets

Synthetic and real data are reported in separate sections and are never pooled.

### 2.1 Synthetic invoices (generated here)

Command: `make synth`, which runs `python -m eval.synth.generate --n 300 --seed 7 --out data/synth`. The output is deterministic for a given seed, apart from PDF timestamps.

- **How truth is made.** Each record is sampled first (Faker, Decimal arithmetic only, money as two-decimal strings, ISO dates, ISO 4217 currencies) and rendered second (Jinja2 into HTML, WeasyPrint into PDF). The truth is the sampled record, not something read back from the picture, so it is exact by construction.
- **Templates.** 18 HTML templates. t01 to t12 form the dev split, t13 to t18 the test split. Splitting is by template, never by sample, so test documents use layouts the dev split never shows.
- **Locales.** de, en_GB, en_US and fr, each with its own number separators, date format and currency. Fonts are bundled (`eval/synth/fonts/`), so rendering never falls back to a host font.
- **Planted difficulty.** Some invoices carry a discount, shipping, a credit-note layout or several pages. About one in ten omits a field from the page (customer name, subtotal or tax), and the truth for that field is null, which is what makes the hallucination rate measurable.
- **Splits.** 300 documents: 204 dev, 96 test. Dev is used for tuning and calibration. Test is scored once.
- **Clean and scanned copies.** `synth` uses `clean.pdf`, a born-digital PDF with a text layer. `synth_scan` uses the same invoices rasterised and degraded: skew up to 3 degrees, blur, JPEG compression, speckle, and an Augraphy ink or photocopy layer when Augraphy runs. The test split gives 96 scans. Scan sample ids equal the clean ones.
- **Streams.** Several invoices concatenated into one PDF with true page ranges, for document splitting. The final run uses held-out streams (`streams_test/`) built only from the 96 test-split invoices: 29 streams of 2 to 5 invoices, 67 cut points, every test invoice used once. The earlier `streams/` set (10 streams, 32 dev and 8 test invoices) is for dev iteration only, because it reuses tuning documents.
- **Register.** A spreadsheet (`register.xlsx`, `register.csv`) of the same invoices with deliberately injected mismatches (`register_mismatches.json`), for reconciliation. The final run uses the held-out register (`register_test.*`), built only from the test-split invoices: 96 rows, 24 injected mismatches (8 `total_changed`, 8 `row_removed`, 8 `row_added`), 80 non-injected invoices; the injected rate is 8% per kind. The earlier all-300 register (4% per kind) is for dev iteration only. Both held-out sets are deterministic (seed 7) and written beside, never over, the per-invoice files. `eval.run --split test` records the split and invoice ids in the result file.
- **Scale.** One PDF of 1000 pages holding 727 fresh synthetic invoices (seed 4242, `data/synth_scale/`, all 18 templates and 4 locales, 1 to several pages each; not the dev or test documents), built by `python -m eval.scale` as the concatenation of the invoices' clean PDFs up to the invoice that reaches 1000 pages, with 726 cut points. `eval.run --dataset scale` uploads that one file and waits up to 3 h (`EVAL_SCALE_TIMEOUT_H`; 8 h in the DGX runs, section 8). It records wall time, pages per minute, file status, documents and invoices produced, boundary F1 against the 726 cut points (one stream, so no interval), field accuracy over all 727 truth invoices (each extracted invoice is matched to the truth invoice whose page range it overlaps most; an invoice nobody extracted scores every field missed, extra over-split invoices are counted, the 8 scalar fields are scored, line items are not), failures by error_code, and peak worker and OCR container memory from read-only `docker stats` samples every 5 s. The sampler reads only the docker of the machine running the harness, so it runs only when the stack is on that machine (`EVAL_BASE_URL` on localhost) and keeps only that stack's own `worker` and `ocr` containers (compose project `EVAL_COMPOSE_PROJECT`, default `docintel`). For a remote stack the report says memory was not measured on the run host. Truth null fields count as correct when not hallucinated, as elsewhere, so unextracted invoices still receive credit for those; read "all fields correct" and the per-field table next to the field accuracy.
- **Scored fields.** All nine: invoice_number, invoice_date, supplier_name, customer_name, subtotal, tax, total, currency, line_items.
- **Limit.** The invoices are cleaner than real ones, so synthetic scores are an upper bound.

### 2.2 CORD v2 (real, test split, 100 receipts)

- Source: `naver-clova-ix/cord-v2` on Hugging Face. Licence: CC BY 4.0.
- Scored fields (`eval/datasets/cord.py`): line_items, subtotal, tax, total.
- Mapping: `menu` entries become line items (name, count, unit price, price). Priced sub-lines become rows of their own. `sub_total.subtotal_price`, `sub_total.tax_price` and `total.total_price` give subtotal, tax and total. CORD prints Indonesian amounts such as `60.000` for 60000, so only the loader reads a lone dot followed by three digits as a thousands mark. The scorer never does.
- Does not label: supplier, customer, invoice number, invoice date, currency. The receipts are mostly Indonesian restaurant and shop receipts, photographed, so they say little about European invoices. CORD often prints no quantity, so that cell is null in truth and not scored.

### 2.3 SROIE 2019 (real, test split, 347 receipts)

- Source: `rth/sroie-2019-v2` on Hugging Face. Licence: unclear, so the script downloads it and nothing is committed or redistributed.
- Scored fields (`eval/datasets/sroie.py`): supplier_name (from `company`), invoice_date (from `date`), total.
- Mapping: dates are read day first (Malaysian receipts) into ISO. A date that cannot be parsed is kept as raw text, so it scores as wrong rather than disappearing. A US-ordered record is swapped only when the month slot exceeds 12. Totals go through the same money parser as the scorer.
- Does not label: line items, subtotal, tax, invoice number, customer, currency.

Both real sets download into `data/hf/` on first use. `data/` is git-ignored.

## 3. Metrics

Definitions are in `eval/metrics.py`. Failed documents are never dropped: they stay in every denominator and score as missed fields.

**Normalisation.** Money is parsed to a Decimal and compared exactly (10.004 and 10.00 differ, trailing zeros do not). Dates compare as ISO dates. Invoice numbers drop everything except letters and digits and are case-folded. Currency is upper-cased. Names and descriptions are case-folded with punctuation removed.

**Outcome classes, per field.**

| Class | Truth | Prediction |
|---|---|---|
| correct | value | same value after normalisation |
| wrong | value | a different value |
| hallucinated | null | a value |
| missed | value | null |
| correct_null | null | null |

**Precision, recall, F1.** Precision is correct / (correct + wrong + hallucinated). Recall is correct / (correct + wrong + missed). F1 is their harmonic mean. An empty denominator gives n/a, never zero.

**Hallucination rate.** hallucinated / (hallucinated + correct_null), the share of fields whose truth is null where the system invented a value. The report also shows how many documents had at least one.

**Line items.** Predicted rows are paired one-to-one with truth rows (Hungarian assignment, `scipy`). The pairing prefers, in order: more full matches, more description-aligned pairs, more correct cells. A pair is a true positive only when every scored cell is right: description similarity of at least 0.8 (difflib ratio, to allow OCR-level noise), and quantity, unit price and amount equal as numbers. A null prediction is never right. A null truth cell is not scored. Line-item precision is true positives over predicted rows, recall over truth rows, F1 their harmonic mean, summed over documents. Per-column tables give correct cells on description-aligned rows, with precision over predicted non-null cells (a value where the truth is empty counts against it) and recall over non-null truth cells. Result files written before this scorer carry no `scorer` stamp and are labelled LEGACY (description and amount only).

**Document success rate.** Share of documents whose status is `completed` or `completed_with_errors`. This says the pipeline finished, not that it was right.

**All fields correct.** Share of documents that finished, have every scored field correct or correct_null, and whose line items have true positives equal to both truth and predicted row counts.

**Needs-review rate.** Share of documents that produced an invoice and were routed to review.

**Calibration.** Expected calibration error with 10 equal-width bins, over predicted fields that have a confidence and an outcome of correct, wrong or hallucinated. Risk-coverage: fields sorted from most to least confident, error rate among the fraction kept.

**Document splitting.** Boundaries are cut points: the first page of every document except the first. Boundary precision, recall and F1 are computed from true positives, false positives and false negatives summed over streams.

**Reconciliation.** Accuracy of the verdict on injected register mismatches, per kind, plus false alarms on non-injected invoices. The API names each reconciliation item by its left and right invoice ids; the harness reads both files' invoice lists to turn them into invoice numbers and keys each item by the register's number, or by the number extracted from the PDF when the item has no register row. A misread invoice number in the PDF therefore shows up as a missed detection or a false alarm, which is a product result.

**Timing and cost.** Wall time per document and per page, and server time (file created to terminal status), as p50 and p95 over warm documents. The first N documents (N is the concurrency) start together on a possibly cold system and are listed separately as cold. Duplicates are not timed. Throughput is documents per minute from run start to end. Cost is USD per document and mean tokens in and out. Local runs report tokens and no price.

**Intervals.** 95% bootstrap percentile intervals, 1000 resamples with a fixed seed. Documents are resampled, not fields, because fields within a document are not independent. Boundary intervals resample streams, reconciliation intervals resample items. Line-item F1 resamples documents and recomputes the pooled ratio.

**Denominators.** Every table row states its denominator. Nothing is pooled across datasets, arms or runs.

## 4. Protocol

- **Held-out rule.** Dev data (synthetic templates t01 to t12) is for tuning and calibration. The test sets (synthetic t13 to t18, CORD test, SROIE test) are run once, after the pipeline freeze. A test run that is repeated after a change is reported as a new run with a new run id, and the earlier file stays in `eval/results/`.
- **Frozen system.** Build id, prompt versions, model revision and the live `/config` values are recorded in each result file and printed in the report's provenance table. `eval.run` refuses to start when `/config` contradicts `--provider`, `--ocr` or `--ablation`.
- **Local model only.** Final runs use the local model (Qwen3.5-9B, FP8, served by vLLM). Cloud runs spend money and need `EVAL_ALLOW_PAID=1` plus owner approval. Cloud comparison rows appear only if such a run was made. No cloud run was made for the final evaluation, so every result is from the local model. The later DGX Spark runs (section 8) are local too: self-hosted Qwen3.5-9B and Qwen4-35B-A3B.
- **Concurrency.** The harness default is 6 documents in flight. Latency at concurrency above 1 includes queueing and is labelled so. A separate `--concurrency 1 --limit 20` pass (`make eval-latency`) gives unloaded latency. The DGX runs used other values (section 8). Values used in the published final runs: harness concurrency 12 for every run except the latency run (concurrency 1, 20 documents), and the worker's LLM queue at `LLM_CONCURRENCY` 8 (`/config` reports `llm_concurrency` 8 in every final result file). Both values were chosen on dev data before the freeze: on 60 dev documents, 8.8 to 8.9 documents per minute at 12/8 against 5.1 at 6/4, with accuracy inside the run-to-run spread.
- **Clean start.** Duplicates of earlier uploads come back as cached results, so `eval.run` aborts if the stack may already hold the bytes, and a run containing a duplicate of a file from outside the run is marked INVALID in the report. A dataset can also contain the same file twice: the SROIE test split holds three byte-identical image pairs (0009/0012, 0075/0076, 0036/0344, same labels). The second copy then comes back as `duplicate_of` the first upload of the same run. The report scores such a copy with the original's prediction against the copy's own truth, leaves it out of every timing, and names the pairs; it does not mark the run INVALID for it.
- **Calibration is hand-set.** The confidence coefficients shipped in `services/core/src/docintel/pipeline/calibration.json` are set by hand (`"fitted": false`). The only fit made so far came from an invalid, legacy-scored dev run and produced coefficients with the wrong sign for `grounded_exact` and `arith_fail`. `eval.calibrate` now refuses to write such a fit, and that file is not shipped. ECE is therefore measured for hand-set confidences. The report prints `calibration_fitted` from the live `/config` for every run, and flags a mismatch with the checkout's file. Fit status at the final runs: `calibration_fitted` is false in the live `/config` of every final result file, so every confidence and ECE in the report comes from the hand-set coefficients.
- **Reader label.** Pages report the engine that read them. The report names the reader as verified only when OCR pages show it; text-layer runs have no OCR page, and file-level runs (streams, register, scale) carry no page engines, so they read "per /config, not verified per page". The PaddleOCR-VL reader ablation was not re-run for the final evaluation (its GPU profile changes the LLM's memory and concurrency, which would confound it).
- **Cleanup.** Uploaded files are deleted after each run unless `--keep-files`; ids that could not be deleted are logged in the result file.

## 5. Ablations

An ablation restarts the worker with one environment override (`make eval-ablate ABL=<name>`, `eval/ablate.sh`). The script checks the value inside the container, waits for `/config` to show the new value with a settings timestamp newer than the worker start, runs `eval.run`, and restores the worker. A failed check runs nothing. Runs are named by the live config they recorded, not by their flags.

| Name | Switch | Question |
|---|---|---|
| none | local defaults: `extract_send_images=ocr_pages`, `second_reader=always`, `grounding_mode=on` | baseline |
| no_grounding | `GROUNDING_MODE=off` (needs `EVAL_MODE=true`) | what grounding removes: the hallucination rate |
| no_second_reader | `SECOND_READER=off` | value of the second extraction pass |
| text_only | `EXTRACT_SEND_IMAGES=never` | text without page images |
| text_image | `EXTRACT_SEND_IMAGES=always` | text plus image on every page |
| reader | `OCR_ENGINE=paddleocr_vl` against RapidOCR | CPU reader versus GPU reader |
| provider | `--provider claude` | cloud versus local (paid) |

**Why text_only is skipped on text-layer data.** The synthetic PDFs are born-digital (187 of 188 dev-snapshot pages were read from the text layer). The local baseline already sends no image for a text-layer page, so `text_only` would be identical to baseline and `eval.run` refuses it on synth, streams and register. On those datasets the comparison arm is `text_image`. `text_only` is run on `synth_scan`, CORD and SROIE, where pages are images. The baseline on born-digital data must never be described as "text plus image".

## 6. Threats to validity

- **Synthetic templates overlap with tuning.** The generator, its fields and the pipeline were developed together. Test templates are unseen layouts, but they come from the same generator, the same vocabulary and the same locales as the dev templates the system was tuned on. Synthetic scores are an upper bound and say little about unfamiliar vendors.
- **Small CORD sample.** 100 receipts give wide intervals, and CORD labels only four fields. CORD test images were also used earlier in a 30-image reader comparison (spec section 17), so they are not untouched; later tuning used the CORD validation split.
- **SROIE is narrow.** Three fields, Malaysian receipts, an unclear licence, and day-first dates mapped by a heuristic.
- **First invoice only.** Only `invoices[0]` of each document is scored. A document that was split into several invoices is judged on one, and a wrong first split is not separated from wrong extraction. Splitting is measured separately on streams.
- **LLM nondeterminism.** Temperature is 0, but vLLM output can change with batching and concurrency, so rerunning the same set can move individual documents. Two measurements exist. The latency run repeated the first 20 synthetic test documents under the same build and arm at concurrency 1: 1 of 160 header outcomes changed and 1 document's line items changed (`eval.diagnose`, section Rerun spread). Before the freeze, three 4090 runs of the same 60 dev documents gave: per-field F1 moved by at most 0.018 (customer_name 0.946 to 0.964, subtotal 0.956 to 0.973, supplier_name 0.850 to 0.860, the other five identical), line-item F1 0.963 to 0.966, review rate 0.533 to 0.567, hallucinations 2 to 3. On the synthetic test set, the baseline and the no_second_reader arm differ in only 2 of 768 header-field outcomes (documents 0249 and 0286), which bounds noise and the second reader's effect together. Single documents can still swing: synthetic test 0175 lost 30 of 60 rows in the baseline run and kept all 60 in two other runs.
- **Concurrency affects timing.** Latency at concurrency 12 includes queueing and is not a single-user figure. Only the concurrency-1 run (20 documents, 19 warm) gives unloaded latency, so its p95 rests on 19 values.
- **CPU contention during two 4090 runs.** From 12:10:19 to 12:42:24 UTC a second copy of the stack ran a 60-document dev check on this machine's CPU, with its LLM on DGX Spark (GB10). That window covers the synth_scan test run (12:11:16 to 12:28:51) and the concurrency-1 latency run (12:29:43 to 12:42:09). Their timings may be slower than on a quiet machine; their accuracy is not affected.
- **Hand-set calibration.** ECE describes untrained coefficients, not a calibrated model.
- **Register re-run on a rebuilt image.** The first register run scored 0 of 24 because the harness read invoice numbers from fields the reconciliation API does not return. The harness was fixed (with tests) and only the register test was run again, on the 4090 dev stack, which by then ran a rebuild with a post-freeze fix (picklable LLM error classes and a docstring; build_id 2532a9a7c993 instead of 409b088033dc). The reconciliation and extraction logic is unchanged (the only change in `pipeline/ground.py` is a docstring), but the re-run did not use the byte-identical image of the other runs.
- **Two hosts, one model.** Most final runs ran on the RTX 4090. The scale run and SROIE ran on an RTX PRO 6000 with the same images, build and model after a parity gate on dev data (see HARDWARE.md). Timings from the two hosts are not comparable, and the report names the host in each run id. The DGX Spark (GB10) columns add a third hardware class and other settings (section 8); their speeds are not comparable with these or with each other.
- **Layout variance is larger than the interval shows.** The bootstrap resamples documents, but failures cluster by template. On the synthetic test set, all fields correct by template runs from 0.188 (t17) to 0.625 (t13), and resampling the 6 templates gives about [0.27, 0.52] against the published [0.302, 0.490] (figures from the final review, see SUMMARY.md).
- **Confidence does not single out wrong values.** ECE is computed over all fields, most of them right. On clean synthetic invoices, 15 of the 27 wrong or invented header values carry confidence 0.85 or more and no issue on that field (final review, see SUMMARY.md).
- **Skew on scans.** The synthetic scans were never tuned on, and a 2-degree rotation of one page halved its correct rows in a probe. 326 of 1724 predicted scan rows pair the description of one row with the numbers of another.
- **Scale row scores headers only.** "All fields correct" on the 1000-page run covers the 8 header fields, without line items, and 67% of its invoices use dev templates.
- **Some inputs are outside the repository.** The dev60 and parity-gate result files quoted in HARDWARE.md stay in the development machine's job directory (`<job dir>/{dev60,helper,dgx}/`); the RTX PRO 6000 host report is in [`hosts/`](hosts/), and no DGX Spark host report is published.
- **Throughput ceiling.** The worker's `LLM_RPM` (50 model call starts a minute) applies to every published run (the DGX runs used 120 or 240, section 8), so throughput figures, receipts and the 1000-page run especially, may be rate-limited rather than model-limited.
- **Duplicate handling.** A duplicate upload would hide a real result behind a cached one; runs with duplicates of files from outside the run are invalid and excluded from conclusions. The three byte-identical SROIE pairs are scored twice with one prediction, so they count twice in the SROIE denominator (347).

## 7. Reproduce

```bash
make up                       # dev stack (project docintel, https://localhost:8443); GPU: add -f compose.gpu.yaml
make models                   # pinned model weights into the host cache
make synth                    # 300 synthetic invoices, seed 7, into data/synth
make eval-ca eval-user        # Caddy root CA and the eval admin; then export EVAL_CA_BUNDLE, EVAL_EMAIL, EVAL_PASSWORD
uv run --project eval python -m eval.run --dataset synth --split test --provider local --dry-run
make eval                     # synth, synth_scan, cord, sroie, streams, register on the test split
make eval-latency             # concurrency 1, 20 documents
make eval-ablate ABL=no_second_reader
DATASET=synth_scan make eval-ablate ABL=text_only
make report                   # renders docs/evaluation/REPORT.md from eval/results/*.json
cd eval && env -u PYTHONPATH uv run pytest -q    # harness tests, no stack needed
```

`make report` splices `docs/evaluation/SUMMARY.md` into the report's Summary section when that file exists. REPORT.md is regenerated on every run, so hand-written text belongs in SUMMARY.md.

## 8. The DGX Spark evaluation (the two DGX columns)

After the published run, the same held-out sets were run twice more with the LLM on NVIDIA DGX Spark (GB10): once with the same Qwen3.5-9B snapshot and once with Qwen4-35B-A3B. [SUMMARY.md](SUMMARY.md) puts the three side by side; [HARDWARE.md](HARDWARE.md) gives the serving settings and the settings of every run.

**What changed and what did not.** Only where the LLM runs, and for the second model the model itself. The document pipeline stayed on the x86 host's CPU, and no prompt, schema, grounding, second-reader, calibration, temperature or token-limit setting was changed. Fixes made during these runs were to the harness and the serving infrastructure only. Both DGX columns ran build `9cfda60336d9`, not the published `409b088033dc`; SUMMARY.md says what that means for review counts.

**Harness additions** (additive and tested): `eval.run --run-info KEY=VALUE` stores where and how a run was served (hardware, server builds, `LLM_RPM`, concurrency) as `run_info` in the result file; `EVAL_SCALE_TIMEOUT_H` sets the 1000-page wait (default 3 h, 8 h in the DGX runs); `EVAL_FILE_TIMEOUT_S` sets the per-file wait (3600 s for the 9B, 7200 s for Qwen4). The report reads `run_info` into its Model and Hardware columns, and prints commands without `--run-info` values or local paths.

**Serving.** The DGX Spark runs used identical DGX Spark (GB10) hardware serving the same model files behind a load balancer or a hosted endpoint, and each server was checked against a reference on a 60-document development subset (dev60) before use: plus or minus 0.02 around the reference's dev60 runs on every gated metric, zero failed documents, one resample allowed. The reference was itself a DGX Spark server, not the 4090 (see SUMMARY.md, "Parity"). Some datasets were re-run after infrastructure interruptions; only complete runs are scored. Throughput on DGX Spark is not comparable with the single-GPU numbers.

**Concurrency.** Harness / LLM concurrency was 8 / 4 to 24 / 24 depending on the model and dataset (per run in HARDWARE.md). Most values come from dev60 measurements; some were set from server capacity without a measurement. 24 / 24 was measured on text-layer data only, so the image datasets stayed at 16 / 16. `LLM_RPM` was raised to 120 (240 for some Qwen4 runs) as a throttle only; the published runs kept the default 50.

**Failures, reruns and retries.**

- A failed document stays in every denominator.
- A broken run was stopped, moved to `eval/results/superseded/` and rerun from the start with a new label (`-rerun`, `-pool2`). Superseded files are never scored.
- At most one transport retry of the failed documents was allowed. It is written as its own labelled file (`-retry`) and is never merged into the run it retries.
- Times and speeds from different hardware or concurrency settings are not comparable. Several stacks shared the x86 host's CPU during the DGX runs, so DGX timings may be pessimistic.
