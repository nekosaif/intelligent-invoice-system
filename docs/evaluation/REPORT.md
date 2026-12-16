# Evaluation report

How the numbers are produced: [METHOD.md](METHOD.md) (datasets, metrics, protocol, threats to validity). Machine and serving settings: [HARDWARE.md](HARDWARE.md).

## Summary

### Three-way comparison (added 2026-12-15)

The same frozen pipeline was evaluated three times on the same held-out sets. The columns below are:

- **Qwen3.5-9B, RTX 4090 (published).** The evaluation published on 2026-12-13 (from "Published evaluation" down). SROIE and the 1000-page file ran on an RTX PRO 6000.
- **Qwen3.5-9B, DGX Spark.** The same model snapshot (FP8), served by vLLM on NVIDIA DGX Spark (GB10).
- **Qwen4-35B-A3B, DGX Spark.** A larger mixture-of-experts model (NVFP4 weights, served as `qwen4-35b-a3b`), also on DGX Spark (GB10).

In both DGX columns only the LLM ran on DGX Spark. The document pipeline (parser, OCR, embeddings, worker, database) ran on the x86 host's CPU; that machine's GPU ran no model. The DGX Spark runs used identical DGX Spark (GB10) hardware serving the same model files behind a load balancer or a hosted endpoint, and each server was checked against a reference on a development subset before use ([HARDWARE.md](HARDWARE.md), [METHOD.md](METHOD.md) section 8). Times are UTC.

Every number in this section comes from the result file named in its table and is rendered the same way by `python -m eval.report` (the side-by-side tables of the rendered report repeat them). Intervals are 95% bootstrap intervals over documents (streams for splitting, items for the register). Different columns are independent runs, not paired tests. Speeds are shown only as context: the hardware, the serving setup and the concurrency differ between columns and between datasets, so no speed in one column is comparable with a speed in another.

#### Read these first

- **Build.** The published runs used build `409b088033dc` (the register re-run `2532a9a7c993`). Every DGX result file, in both DGX columns, records build `9cfda60336d9`. That image is the development image `41831fa6c965` plus a two-file change that lets the worker send an API key file to the LLM endpoint. The development image was built one minute after the report on the two post-evaluation routing fixes (see "Post-evaluation changes" below), so it very likely carries them; nobody diffed it against `409b088033dc`. Those fixes change which documents go to review, not any extracted value. **Review counts in the two DGX columns are therefore not directly comparable with the published column.** Field and line-item scores are not affected. Prompt versions are the same in all three (extract `c9b99fe2b0e6`, verify `ba0439729dd9`), and `calibration_fitted` is false in every file.
- **Settings per dataset.**
  - Qwen3.5-9B on DGX Spark: image datasets at harness 16 / LLM 16, text-layer datasets at 24 / 24 (the clean synthetic baseline at 16 / 16). `LLM_RPM` was 120 (a throttle that was never the limit).
  - Qwen4-35B-A3B on DGX Spark: synth clean, synth scans, latency, streams, register and the two synthetic ablations at harness 8 / LLM 4 and `LLM_RPM` 120, through a hosted endpoint. CORD, SROIE and the text-only scan arm at 16 / 12 and `LLM_RPM` 240. The 1000-page file at LLM 4 and `LLM_RPM` 240.
  - Published: RTX 4090 (RTX PRO 6000 for SROIE and scale), harness 12 / LLM 8, `LLM_RPM` 50 (the default; the files do not record it).
- **Parity.** The published hosts were gated against the 4090's dev runs. The DGX Spark servers were checked against a DGX Spark reference instead (METHOD.md section 8), and that reference was never gated against the 4090. Read side by side, the reference's dev60 review rate (0.600) and one of its two all-fields values (0.483) fall outside the 4090 gate band (review 0.533 to 0.567, all fields 0.517 to 0.550, each plus or minus 0.02); the newer build's routing fixes may explain the review rate, but that is not verified. The agreement between the two 9B columns below is therefore an observation on held-out data, not a gate result.
- **Failures and reruns.** Some datasets were re-run after infrastructure interruptions. Only complete runs are scored; every broken attempt is in `eval/results/superseded/`.

#### Headline

| Dataset (denominator) | Qwen3.5-9B, RTX 4090 (published) | Qwen3.5-9B, DGX Spark | Qwen4-35B-A3B, DGX Spark |
|---|---|---|---|
| Synthetic clean: all fields correct (96 documents) | 0.396 [0.302, 0.490] | 0.385 [0.292, 0.479] | 0.448 [0.344, 0.542] |
| Synthetic clean: line-item F1 (2167 truth rows) | 0.940 [0.893, 0.982] | 0.982 [0.971, 0.991] | 0.777 [0.720, 0.830] |
| Synthetic scans: all fields correct (96 documents) | 0.010 [0.000, 0.031] | 0.000 [0.000, 0.000] | 0.031 [0.000, 0.073] (15 of 96 failed) |
| Synthetic scans: line-item F1 (2167 truth rows) | 0.377 [0.293, 0.467] | 0.375 [0.288, 0.462] | 0.172 [0.107, 0.239] |
| CORD: all fields correct (100 receipts) | 0.200 [0.120, 0.280] | 0.190 [0.110, 0.270] | 0.260 [0.180, 0.350] |
| SROIE: all fields correct (347 receipts) | 0.599 [0.545, 0.654] (RTX PRO 6000) | 0.597 [0.542, 0.651] | 0.683 [0.634, 0.732] |
| Splitting: boundary F1 (29 streams, 67 cut points) | 0.993 [0.977, 1.000] | 0.993 [0.977, 1.000] | 0.993 [0.977, 1.000] |
| Register: injected mismatches detected (24) / false alarms (80) | 23 / 5 | 23 / 5 | 22 / 4 |
| 1000-page file: boundary F1 / field accuracy (726 cuts / 727 invoices x 8 fields) | 0.998 / 0.949 (RTX PRO 6000) | 0.996 / 0.947 | 1.000 / 0.976 (1 document failed) |

#### Synthetic test, clean PDFs

96 documents, 2167 truth line-item rows, 11 fields whose truth is null.

| Measure | Qwen3.5-9B, RTX 4090 (published) | Qwen3.5-9B, DGX Spark | Qwen4-35B-A3B, DGX Spark |
|---|---|---|---|
| Result file | `synth-test-local-baseline-final-20261213T120107` | `synth-test-local-baseline-dgx-9b-20261213T231249` | `synth-test-local-baseline-dgx-q4-20261213T225639` |
| Host; harness / LLM concurrency; `LLM_RPM` | RTX 4090; 12 / 8; 50 (default) | DGX Spark (GB10); 16 / 16; 120 | DGX Spark (GB10); 8 / 4; 120 |
| Finished | 96 of 96 | 96 of 96 | 96 of 96 |
| All fields correct | 0.396 [0.302, 0.490] (38 of 96) | 0.385 [0.292, 0.479] (37 of 96) | 0.448 [0.344, 0.542] (43 of 96) |
| Per-field F1, lowest to highest | 0.851 (customer) to 1.000 (currency, total) | 0.813 (supplier) to 1.000 (currency, total) | 0.939 (invoice number) to 1.000 (currency, subtotal, total) |
| Line-item F1 | 0.940 [0.893, 0.982] | 0.982 [0.971, 0.991] | 0.777 [0.720, 0.830] |
| Line-item precision / recall; predicted rows | 0.940 / 0.940; 2167 | 0.982 / 0.982; 2167 | 0.965 / 0.650; 1460 |
| Hallucinated fields | 3 of 11 | 2 of 11 | 0 of 11 |
| Sent to review (build differs, see above) | 64 of 96 | 62 of 96 | 62 of 96 |
| Documents per minute (not comparable) | 9.585 | 5.620 | 3.173 |

#### Synthetic test, scanned copies

The same 96 invoices, rasterised and degraded; 2167 truth rows, 11 null-truth fields.

| Measure | Qwen3.5-9B, RTX 4090 (published) | Qwen3.5-9B, DGX Spark | Qwen4-35B-A3B, DGX Spark |
|---|---|---|---|
| Result file | `synth_scan-test-local-baseline-final-20261213T121116` | `synth_scan-test-local-baseline-dgx-9b-pool2-20261214T201345` | `synth_scan-test-local-baseline-dgx-q4-rerun-20261214T060356` |
| Host; harness / LLM concurrency; `LLM_RPM` | RTX 4090; 12 / 8; 50 (default) | DGX Spark (GB10); 16 / 16; 120 | DGX Spark (GB10); 8 / 4; 120 |
| Finished | 96 of 96 | 96 of 96 | 81 of 96 (15 `llm_unavailable`, kept in every denominator) |
| All fields correct | 0.010 [0.000, 0.031] (1 of 96) | 0.000 [0.000, 0.000] (0 of 96) | 0.031 [0.000, 0.073] (3 of 96) |
| Per-field F1, lowest to highest | 0.835 (subtotal) to 0.968 (currency) | 0.835 (subtotal) to 0.974 (currency) | 0.748 (subtotal) to 0.898 (currency) |
| Line-item F1 | 0.377 [0.293, 0.467] | 0.375 [0.288, 0.462] | 0.172 [0.107, 0.239] |
| Line-item precision / recall; predicted rows | 0.426 / 0.339; 1724 | 0.423 / 0.337; 1728 | 0.341 / 0.115; 730 |
| Hallucinated fields | 4 of 11 | 4 of 11 | 0 of 11 |
| Sent to review (build differs) | 90 of 96 | 95 of 96 | 78 of 81 that finished |
| Documents per minute (not comparable) | 5.460 | 3.121 | 1.047 |

The 15 Qwen4 failures are all scans with 60 line items. A single extract call on such a scan runs longer than the hosted endpoint lets a request live, so these are request timeouts on the hosted endpoint; 103 of 441 calls in the run timed out. One transport retry of the 15 (`synth_scan-test-local-baseline-dgx-q4-retry-20261214T173028`, a separately labelled 15-document file, not a full run) also finished 0 of 15 through the same endpoint. The 15 stay failed. This is a property of that transport path at those settings, not a measurement of the model. The 9B DGX scan run had 35 HTTP 502s from the load balancer; every affected stage succeeded on a retry, so no document failed.

#### CORD test (real receipts)

100 receipts; subtotal, tax, total and line items are labelled; 271 truth rows; 99 null-truth fields.

| Measure | Qwen3.5-9B, RTX 4090 (published) | Qwen3.5-9B, DGX Spark | Qwen4-35B-A3B, DGX Spark |
|---|---|---|---|
| Result file | `cord-test-local-baseline-final-4090-20261213T135538` | `cord-test-local-baseline-dgx-9b-pool2-20261214T204704` | `cord-test-local-baseline-dgx-q4-20261214T105407` |
| Host; harness / LLM concurrency; `LLM_RPM` | RTX 4090; 12 / 8; 50 (default) | DGX Spark (GB10); 16 / 16; 120 | DGX Spark (GB10); 16 / 12; 240 |
| Finished | 100 of 100 | 100 of 100 | 100 of 100 |
| Finished with an invoice | 99 of 100 | 100 of 100 | 89 of 100 |
| All fields correct | 0.200 [0.120, 0.280] (20 of 100) | 0.190 [0.110, 0.270] (19 of 100) | 0.260 [0.180, 0.350] (26 of 100) |
| Subtotal / tax / total F1 | 0.685 / 0.688 / 0.684 | 0.697 / 0.738 / 0.714 | 0.828 / 0.812 / 0.759 |
| Line-item F1 | 0.370 [0.267, 0.483] | 0.362 [0.258, 0.476] | 0.419 [0.312, 0.512] |
| Line-item precision / recall; predicted rows | 0.393 / 0.351; 242 | 0.379 / 0.347; 248 | 0.466 / 0.380; 221 |
| Hallucinated fields | 8 of 99 | 8 of 99 | 4 of 99 |
| Sent to review (build differs) | 99 of 99 with an invoice | 100 of 100 | 89 of 89 |
| Documents per minute (not comparable) | 15.642 | 24.265 | 26.000 |

#### SROIE test (real receipts)

347 receipts; supplier, date and total are labelled. Three byte-identical pairs are scored as described under "Headline results" below, so 344 images were processed in each run.

| Measure | Qwen3.5-9B, RTX PRO 6000 (published) | Qwen3.5-9B, DGX Spark | Qwen4-35B-A3B, DGX Spark |
|---|---|---|---|
| Result file | `sroie-test-local-baseline-final-pro6000-20261213T134428` | `sroie-test-local-baseline-dgx-9b-pool2-20261214T205125` | `sroie-test-local-baseline-dgx-q4-20261214T105814` |
| Host; harness / LLM concurrency; `LLM_RPM` | RTX PRO 6000; 12 / 8; 50 (default) | DGX Spark (GB10); 16 / 16; 120 | DGX Spark (GB10); 16 / 12; 240 |
| Finished | 347 of 347 | 347 of 347 | 347 of 347 |
| Finished with an invoice (in-run copies scored as their original) | 346 of 347 (0181 without) | 346 of 347 (0181 without) | 344 of 347 (0013, 0181, 0268 without) |
| All fields correct | 0.599 [0.545, 0.654] (208 of 347) | 0.597 [0.542, 0.651] (207 of 347) | 0.683 [0.634, 0.732] (237 of 347) |
| Date / supplier / total F1 | 0.889 / 0.786 / 0.944 | 0.889 / 0.780 / 0.947 | 0.914 / 0.824 / 0.968 |
| Sent to review (build differs) | 346 of 346 with an invoice | 346 of 346 | 344 of 344 |
| Documents per minute over 344 processed (not comparable) | 13.386 | 18.883 | 18.812 |

#### Document splitting (held-out streams)

29 streams of 2 to 5 test invoices, 67 truth cut points.

| Measure | Qwen3.5-9B, RTX 4090 (published) | Qwen3.5-9B, DGX Spark | Qwen4-35B-A3B, DGX Spark |
|---|---|---|---|
| Result file | `streams-test-local-baseline-final-4090-20261213T131221` | `streams-test-local-baseline-dgx-9b-pool2-20261214T211032` | `streams-test-local-baseline-dgx-q4-20261214T075359` |
| Host; harness / LLM concurrency; `LLM_RPM` | RTX 4090; 12 / 8; 50 (default) | DGX Spark (GB10); 24 / 24; 120 | DGX Spark (GB10); 8 / 4; 120 |
| Boundary precision / recall | 0.985 / 1.000 | 0.985 / 1.000 | 0.985 / 1.000 |
| Boundary F1 | 0.993 [0.977, 1.000] | 0.993 [0.977, 1.000] | 0.993 [0.977, 1.000] |

All three runs placed 67 of 67 cuts and one extra cut. Splitting is mostly decided by layout signals, so the model matters little here.

#### Register reconciliation

96 test invoices against a register with 24 injected mismatches (8 per kind) and 80 non-injected invoices.

| Measure | Qwen3.5-9B, RTX 4090 (published) | Qwen3.5-9B, DGX Spark | Qwen4-35B-A3B, DGX Spark |
|---|---|---|---|
| Result file | `register-test-local-baseline-final-4090-harnessfix-20261213T142524` | `register-test-local-baseline-dgx-9b-pool2-20261214T222525` | `register-test-local-baseline-dgx-q4-20261214T084558` |
| Host; harness / LLM concurrency; `LLM_RPM` | RTX 4090; 12 / 8; 50 (default) | DGX Spark (GB10); 24 / 24; 120 | DGX Spark (GB10); 8 / 4; 120 |
| Detected | 23 of 24 = 0.958 [0.875, 1.000] | 23 of 24 = 0.958 [0.875, 1.000] | 22 of 24 = 0.917 [0.792, 1.000] |
| row_added / row_removed / total_changed | 8/8, 7/8, 8/8 | 8/8, 7/8, 8/8 | 8/8, 7/8, 7/8 |
| False alarms | 5 of 80 | 5 of 80 | 4 of 80 |

Every run missed the removal of INV-2025-0267. Qwen4 also missed one total change (B-2025-0105, reported as `missing_right`).

#### One 1000-page PDF (727 fresh synthetic invoices, 726 cut points)

Headers only: "all fields correct" here scores the 8 header fields without line items, and 487 of the 727 invoices use dev templates, so it is not comparable with the synthetic test rows above.

| Measure | Qwen3.5-9B, RTX PRO 6000 (published) | Qwen3.5-9B, DGX Spark | Qwen4-35B-A3B, DGX Spark |
|---|---|---|---|
| Result file | `scale-scale-local-baseline-final-pro6000-20261213T123128` | `scale-scale-local-baseline-dgx-9b-pool2-20261214T234802` | `scale-scale-local-baseline-dgx-q4-rerun-20261214T133242` |
| Host; LLM concurrency; `LLM_RPM` | RTX PRO 6000; 8; 50 (default) | DGX Spark (GB10); 24; 120 | DGX Spark (GB10); 4; 240 |
| File status / error_code | completed / none | completed / none | completed_with_errors / `llm_invalid_output` |
| Invoices produced (truth 727) | 730 | 733 | 727 |
| Boundary precision / recall / F1 | 0.996 / 1.000 / 0.998 | 0.992 / 1.000 / 0.996 | 1.000 / 1.000 / 1.000 |
| Field accuracy (727 invoices x 8 fields) | 0.949 | 0.947 | 0.976 |
| All header fields correct (727 invoices) | 0.680 | 0.680 | 0.835 |
| Exact page range (727 invoices) | 0.996 | 0.992 | 1.000 |
| Failures by error_code | none | none | `{"llm_invalid_output": 2}` |
| Wall time / pages per minute (not comparable) | 4359.294 s / 13.764 | 5433.180 s / 11.043 | 14253.994 s / 4.209 |

The Qwen4 file's `{"llm_invalid_output": 2}` is one document that failed after 5 attempts, counted twice: the harness also counts the file-level error code that the failure set. The 1000-page Qwen4 run needed an 8-hour harness limit (`EVAL_SCALE_TIMEOUT_H`) instead of the default 3 hours.

#### Ablations

Each arm runs on the same 96 test documents as its own column's baseline: synth clean for grounding and the second reader, synth scans for text only.

| Arm | Measure | Qwen3.5-9B, RTX 4090 (published) | Qwen3.5-9B, DGX Spark | Qwen4-35B-A3B, DGX Spark |
|---|---|---|---|---|
| Baseline (from the tables above) | All fields correct / line-item F1 | 0.396 / 0.940 | 0.385 / 0.982 | 0.448 / 0.777 |
| Grounding off | Result file | `synth-test-local-grounding_mode-off-no_grounding-20261213T125325` | `synth-test-local-grounding_mode-off-dgx-9b-pool2-20261214T223946` | `synth-test-local-grounding_mode-off-dgx-q4-no_grounding-20261214T092018` |
| | Host; harness / LLM | RTX 4090; 12 / 8 | DGX Spark (GB10); 24 / 24 | DGX Spark (GB10); 8 / 4 |
| | All fields correct | 0.625 [0.531, 0.719] (60 of 96) | 0.667 [0.573, 0.760] (64 of 96) | 0.635 [0.531, 0.729] (61 of 96) |
| | Line-item F1 | 0.970 [0.929, 1.000] | 0.986 [0.955, 1.000] | 0.758 [0.714, 0.810] |
| | Hallucinated / sent to review | 2 of 11 / 52 of 96 | 2 of 11 / 50 of 96 | 0 of 11 / 54 of 96 |
| Second reader off | Result file | `synth-test-local-second_reader-off-no_second_reader-20261213T130306` | `synth-test-local-second_reader-off-dgx-9b-pool2-20261214T225159` | `synth-test-local-second_reader-off-dgx-q4-no_second_reader-20261214T095004` |
| | Host; harness / LLM | RTX 4090; 12 / 8 | DGX Spark (GB10); 24 / 24 | DGX Spark (GB10); 8 / 4 |
| | All fields correct | 0.406 [0.312, 0.510] (39 of 96) | 0.406 [0.312, 0.500] (39 of 96) | 0.438 [0.333, 0.542] (42 of 96) |
| | Line-item F1 | 0.967 [0.931, 0.990] | 0.935 [0.886, 0.976] | 0.744 [0.684, 0.808] |
| | Hallucinated / sent to review | 2 of 11 / 62 of 96 | 3 of 11 / 61 of 96 | 0 of 11 / 63 of 96 |
| Text only, scans (no page image sent) | Result file | `synth_scan-test-local-extract_send_images-never-text_only-20261213T124215` | `synth_scan-test-local-extract_send_images-never-dgx-9b-pool2-20261214T230245` | `synth_scan-test-local-extract_send_images-never-dgx-q4-text_only-20261214T104214` |
| | Host; harness / LLM | RTX 4090; 12 / 8 | DGX Spark (GB10); 24 / 24 | DGX Spark (GB10); 16 / 12 |
| | Finished | 96 of 96 | 96 of 96 | 96 of 96 |
| | All fields correct | 0.021 [0.000, 0.052] (2 of 96) | 0.010 [0.000, 0.042] (1 of 96) | 0.042 [0.010, 0.083] (4 of 96) |
| | Line-item F1 | 0.335 [0.257, 0.412] | 0.315 [0.241, 0.396] | 0.255 [0.183, 0.337] |
| | Hallucinated / sent to review | 3 of 11 / 87 of 96 | 2 of 11 / 92 of 96 | 0 of 11 / 86 of 96 |

Two comparisons inside a column are not clean. The 9B DGX baseline was served by other DGX Spark servers than its ablations, and per-document outputs depend on which server answered. The Qwen4 text-only arm ran behind the load balancer with no failures, while its scan baseline went through the hosted endpoint and lost 15 documents to request timeouts.

#### Latency, one document at a time

The first 20 synthetic test documents at harness concurrency 1; the first is cold, so 19 warm documents give each p95.

| Measure | Qwen3.5-9B, RTX 4090 (published) | Qwen3.5-9B, DGX Spark | Qwen4-35B-A3B, DGX Spark |
|---|---|---|---|
| Result file | `synth-test-local-baseline-final-latency-20261213T122943` | `synth-test-local-baseline-dgx-9b-pool2-latency-20261214T231601` | `synth-test-local-baseline-dgx-q4-latency-20261214T073547` |
| Host; LLM concurrency | RTX 4090; 8 | DGX Spark (GB10); 24 | DGX Spark (GB10); 4 |
| Per document, warm p50 / p95 | 19.802 s / 83.166 s | 46.644 s / 227.775 s | 27.522 s / 121.542 s |
| Per page, warm p50 / p95 | 19.802 s / 41.583 s | 46.644 s / 113.887 s | 27.522 s / 60.771 s |
| All fields correct (20 documents) | 7 of 20 | 8 of 20 | 10 of 20 |
| Other load on the x86 host's CPU | a second stack checking DGX Spark serving (12:10 to 12:42) | none | other stacks' workers, including the 9B lane's |

With one request at a time, a server decodes at its single-stream speed: about 22 to 23 output tokens per second for the 9B as measured on DGX Spark (GB10), and about 3.4 times that on the 4090. A load balancer cannot make one request faster.

#### Findings

**Where Qwen4-35B-A3B is ahead.**

- SROIE: all fields correct 0.683 [0.634, 0.732] (237 of 347), against 0.597 [0.542, 0.651] for the 9B on DGX and 0.599 [0.545, 0.654] published. Date, supplier and total F1 are all higher (0.914, 0.824, 0.968). The intervals overlap only slightly.
- CORD: all fields correct 0.260 [0.180, 0.350] against 0.190 and 0.200, with wide, overlapping intervals on 100 receipts. Amount F1s are higher (subtotal 0.828, tax 0.812, total 0.759 against 0.685 to 0.738) and it invented 4 of 99 null-truth values against 8 of 99. But 11 of 100 receipts finished without producing an invoice, against 0 and 1 (on SROIE 3 of 347, against 1 and 1).
- Synthetic header fields: all fields correct 0.448 [0.344, 0.542] on clean PDFs against 0.385 and 0.396, again with overlapping intervals. Its lowest header-field F1 is 0.939 (invoice number), against 0.813 and 0.851. Hallucinated fields are 0 of 11 in every Qwen4 synthetic run, including the grounding-off arm.
- The 1000-page file: field accuracy 0.976 and all header fields correct 0.835, against 0.947 to 0.949 and 0.680, with every boundary right (726 of 726).

**Where it is behind.**

- **Line items beyond page 1 on long documents.** 30 of the 96 clean synthetic test documents have 60 line-item rows on 2 or 3 pages. Qwen4 returned all 60 rows on 8 of them. On the other 22 it returned 16 to 34 rows, and every returned row cites page 1 only (checked in the evidence stored in the result file). Every LLM call in that run returned HTTP 200, so this is not a transport failure; the page-2-and-later item chunks came back empty, and the cause was not traced because the pipeline is frozen. Line-item F1 on clean PDFs is 0.777 against 0.982 (9B on DGX) and 0.940 (published). Computed from the per-document counts in the three result files, pooled as `eval.metrics` pools them: on the 66 documents with fewer than 40 rows, line-item F1 is 0.946 (Qwen4), 0.943 (9B on DGX) and 0.946 (published); on the 30 documents with 60 rows it is 0.734, 0.990 and 0.939.
- **Scans.** 15 of 96 scans failed with request timeouts on the hosted endpoint (above), all of them 60-row documents. The other 15 scans with 60 rows finished with 0 to 36 of 60 rows, and on 12 of them every returned row cites page 1 only (result file evidence). Scan line-item F1 is 0.172 against 0.375 and 0.377. All fields correct (0.031, 3 of 96) is not lower than the other columns because on scans almost every document fails its line items in every column.
- **Register:** 22 of 24 detected against 23 of 24.
- **Speed:** at LLM concurrency 4 Qwen4 processed 3.173 clean synthetic documents per minute and 4.209 pages per minute on the 1000-page file. These figures are not comparable with the other columns.

**Grounding off, both models.** Turning grounding off raises all fields correct in every column: 9B on DGX from 0.385 to 0.667 (37 to 64 of 96), Qwen4 from 0.448 to 0.635 (43 to 61), published from 0.396 to 0.625 (38 to 60). On these clean synthetic invoices grounding mostly refuses correct values it cannot find printed exactly (the published analysis below names them), and it prevented no invented value: hallucinations are unchanged for the 9B on DGX (2 of 11 in both arms) and 0 of 11 in both Qwen4 arms. The trade-off is the one described for the published run: what grounding buys is shown on CORD, where it turns amounts misread by a factor of 1000 into empty fields for a reviewer. That CORD analysis was made on the published run only and was not repeated for the DGX columns. Line-item F1 barely moves with grounding off (0.982 to 0.986 for the 9B on DGX, 0.777 to 0.758 for Qwen4), so the Qwen4 line-item gap is not a grounding effect.

**The 9B on DGX Spark against the published 9B.** Same model snapshot, different servers, kernels and build; the two columns agree closely on held-out data. All fields correct differs by one document on synth clean (37 against 38 of 96), synth scans (0 against 1), CORD (19 against 20) and SROIE (207 against 208); the grounding-off arm differs by 4 documents (64 against 60) and the second-reader-off arm not at all (39 and 39). Splitting and the register are identical (boundary F1 0.993, 23 of 24 with 5 false alarms), and on the 1000-page file field accuracy is 0.947 against 0.949 with the same 0.680 all header fields correct. The largest gap is clean line-item F1, 0.982 against 0.940: on the 30 long documents it is 0.990 against 0.939, and the published run is the one that left 30 of 60 rows of document 0175 incomplete, which other runs got right (see "Grounding ablation" below). Review counts differ (synth scans 95 against 90 of 96), but the builds differ in exactly the routing that decides review: recomputed offline with the routing fixes, the published scan run sends 96 of 96 to review. None of this is a gate result (see "Parity" above).

### Published evaluation: Qwen3.5-9B on an RTX 4090 (2026-12-13)

Everything from here to the end describes the published run.

This summary is written by hand. Every number in it is copied from the rendered tables below, from the result file named next to it, or from [DIAGNOSTICS.txt](DIAGNOSTICS.txt), which `python -m eval.diagnose` writes from the same result files. Intervals are 95% bootstrap intervals over documents. The one exception is the section "What the final review found" near the end: its figures come from an independent review (Claude Fable) that recomputed them from the same result files and probed the live stack, and they are labelled as such.

All final runs used the frozen pipeline with the local model (Qwen3.5-9B, FP8) and hand-set confidence coefficients (`calibration_fitted` false in every result file). No cloud model was evaluated. Most runs ran on an RTX 4090. The 1000-page scale run and SROIE ran on an RTX PRO 6000 that first passed a parity gate on dev data (see [HARDWARE.md](HARDWARE.md)).

### Headline results

| Dataset (run) | Documents | Finished | All fields correct | Per-field F1 | Line-item F1 | Hallucinated fields | Sent to review |
|---|---|---|---|---|---|---|---|
| Synthetic test, clean PDFs (`synth-test-...-final-20261213T120107`) | 96 | 96 of 96 | 0.396 [0.302, 0.490] | 0.851 (customer) to 1.000 (currency, total) | 0.940 [0.893, 0.982] | 3 of 11 null-truth fields | 64 of 96 |
| Synthetic test, scanned copies (`synth_scan-...-final-20261213T121116`) | 96 | 96 of 96 | 0.010 [0.000, 0.031] | 0.835 (subtotal) to 0.968 (currency) | 0.377 [0.293, 0.467] | 4 of 11 | 90 of 96 |
| CORD test, receipts (`cord-test-...-final-4090`) | 100 | 100 of 100 | 0.200 [0.120, 0.280] | subtotal 0.685, tax 0.688, total 0.684 | 0.370 [0.267, 0.483] | 8 of 99 | 99 of 99 with an invoice |
| SROIE test, receipts (`sroie-test-...-final-pro6000`, RTX PRO 6000) | 347 | 347 of 347 | 0.599 [0.545, 0.654] | date 0.889, supplier 0.786, total 0.944 | not labelled | not measurable (no null truth) | 346 of 346 with an invoice |

The failure rate, counted as documents that ended `failed` or `rejected`, is 0 in every final run. Finishing is not the same as being right: one CORD receipt (0020) and one SROIE receipt (0181) completed without producing an invoice, and they score as missed fields. All fields correct is strict. One wrong field or one wrong line-item cell fails the whole document.

The SROIE run first rendered as INVALID with 3 duplicates. Those were not leftovers on the stack. The SROIE test split contains three byte-identical image pairs with identical labels (0009/0012, 0075/0076, 0036/0344), and the system returned each second copy as a duplicate of the first upload in the same run. The report now scores each copy with the original's prediction against its own label and leaves it out of the timings. SROIE therefore shows 347 of 347 finished and a throughput over 344 processed images. The pairs still count twice in the 347.

### Splitting, reconciliation and the 1000-page file

| Test | Result | Denominator | Source |
|---|---|---|---|
| Document splitting (held-out streams) | boundary F1 0.993 [0.977, 1.000], precision 0.985, recall 1.000 | 29 streams, 67 cut points | `streams-test-...-final-4090` |
| Register reconciliation (re-run after a harness fix, pipeline unchanged) | 23 of 24 injected mismatches detected, 0.958 [0.875, 1.000]; 5 false alarms | 24 injected (8 per kind), 80 non-injected invoices | `register-test-...-harnessfix-20261213T142524` |
| Scale: one 1000-page PDF (RTX PRO 6000) | completed in 4359.294 s (13.764 pages per minute), 0 failures, boundary F1 0.998, 730 invoices for 727 true ones, field accuracy 0.949, all fields correct 0.680, exact page range 0.996 | 727 invoices, 726 cut points, 1000 pages | `scale-scale-...-final-pro6000` |

The first register run reported 0 of 24 detected and 0 false alarms out of 0 non-injected invoices. That was a harness bug. The API names reconciliation items by invoice id, and the client looked for invoice numbers that the response never contains, so every item came back unknown. The client now resolves the ids through both files' invoice lists (with tests), and only the register test was run again, on the 4090. The stack had been rebuilt after the final runs with a post-freeze fix (picklable LLM error classes and a docstring), so this run's build_id is 2532a9a7c993 rather than 409b088033dc. Reconciliation and extraction logic did not change. The broken first file is kept in `eval/results/superseded/`.

The remaining register errors are product results. The one undetected removal (INV-2025-0267) has no item with its number. The reconciliation did return one `missing_left` item whose PDF invoice has no extracted number, which is most likely this invoice, but the result file cannot show it. In the clean synthetic run the same invoice (sample 0266) lost its number to a grounding refusal (`not_visible`). All 5 false alarms are invoice-date differences where the extracted date has day and month swapped (for example 2025-06-08 against 2025-08-06). These are the same misreads that lower the synthetic date F1.

The scale run's peak-memory row now reads "not measured on the run host". The first render listed this machine's containers, unrelated projects included, while the run was on the PRO 6000. The sampler now runs only for a stack on the harness machine and keeps only that stack's worker and OCR containers. The PRO 6000's GPU held only our vLLM process (21,504 MiB, 0 % utilisation) when its queue started (`eval/results/logs/pro6000-gpu-at-start.txt`). Nobody checked it again during the run.

### Speed (RTX 4090)

| Measure | Value | Denominator |
|---|---|---|
| Throughput, synthetic clean, 12 documents in flight | 9.585 documents per minute | 96 documents (132 pages) |
| Throughput, synthetic scans, 12 in flight | 5.460 documents per minute | 96 documents |
| Latency per document, one at a time, warm p50 / p95 | 19.802 s / 83.166 s | 19 warm documents, so the p95 rests on 19 values |
| Latency per page, one at a time, warm p50 / p95 | 19.802 s / 41.583 s | 19 warm documents |
| Cost per document | no price (local model); on average 9,050 input and 2,460 output tokens per synthetic document | 96 documents |

Latency at 12 in flight includes queueing (synthetic clean p50 51.321 s per document) and is not a single-user figure. The scan run and the latency run overlapped a second copy of the stack, used to check DGX Spark serving, on this machine's CPU (12:10 to 12:42 UTC), so those two timings may be pessimistic. SROIE throughput (13.386 per minute) comes from the PRO 6000 and is not comparable with the 4090 figures. Every throughput here sits under a ceiling: each worker starts at most 50 model calls a minute (`LLM_RPM`, default 50; neither compose file overrides it).

### Why the anomalous numbers look the way they do

**Grounding ablation.** Turning grounding off raised all fields correct from 0.396 to 0.625 on the same 96 documents (38 to 60 documents). Paired by document, the header gap is grounding: it refused 17 correct header values (10 invoice numbers marked `not_visible`, 7 customer names) and 34 correct line quantities marked `not_visible` in 13 documents (28 of them a quantity of 1 or -1). Not all of the line-item gap is grounding: in document 0175 the baseline left quantity, unit price and amount empty on 30 of 60 rows with no grounding note, while both the grounding-off and the second-reader-off runs got all 60 rows right, so those 30 rows are run-to-run variation in the model's output. It also kept 2 wrong supplier names and 64 wrong line quantities out of the data: in two credit notes (0214, 0229) the ungrounded arm stored quantities without their minus sign. It prevented no invented value on this set. All 3 hallucinations in the baseline are subtotals on invoices that print none, filled with the total (0034, 0249) or the tax (0247). Those numbers are printed on the page, so grounding accepts them. The hallucination counts (3 of 11 against 2 of 11) differ by one document, 0249, which is also right in the second-reader-off run, so that difference cannot be attributed to grounding. On clean synthetic invoices, grounding costs more correct values than it keeps wrong ones out. It earns its place where the model misreads, as on CORD.

**CORD amounts.** Subtotal, tax and total recall is about 0.55 with precision 0.86 to 0.96 because most misses are grounding refusals of wrong values. Indonesian receipts print sixty thousand as `60.000`. The extracted value was 60.0, and grounding, which reads a lone dot followed by three digits as a thousands mark, found no 60.0 on the receipt and refused it. That happened to 32 of 95 totals, 22 of 65 subtotals and 10 of 41 taxes (receipts 0000, 0002 and 0005, for example). Grounding turned a value a thousand times too small into an empty field for a reviewer. The model returned nothing for 5 totals, 5 subtotals and 6 taxes, and grounding refused a correct total once (0036, where the OCR read `40:000`). The 8 hallucinations are 6 subtotals and 2 totals where CORD labels none. This is a measured limitation on dot-thousands amounts. An earlier probe of the raw model output found the same pattern: 18 header values off by a factor of 1000 on 30 CORD validation receipts on the 4090, with an older extraction prompt (a rescoring of the 4090 reliability probe whose file is not in the repository; the probe's method and its own counts, 15 to 20 across its variant C runs, are in [`hosts/gate2-report.md`](hosts/gate2-report.md)).

**Synthetic scans.** Scanning drops all fields correct to 0.010, almost entirely through line items. The system predicted 1724 rows for 2167 true rows (37 documents lost 456 rows), and 734 rows were fully correct, against 2038 on the clean PDFs. Of the 80 documents whose line items were fully right on the clean PDF, 75 are not on the scan. Over-splitting explains little of the row loss: 29 scans carry an `uncertain_split` issue, but only 2 were split into two invoices, and their second invoices hold 23 rows. The other rows were dropped inside the one scored invoice; the result files do not record why each row was lost, so OCR line grouping on scans is a likely cause that this evaluation did not verify. Grounding refused line cells whose OCR text did not match: 304 amounts, 226 descriptions, 214 quantities and 137 unit prices. In the header fields the largest cause is again grounding refusing a correct value against imperfect OCR text (15 subtotals, 11 supplier names, 10 invoice numbers, 8 taxes, 7 totals). Next come OCR character errors stored as wrong values, such as the customer name "Grremwood" or invoice numbers with 8 for B and E for F. Sending no page image (the text-only arm) gave more rows (2003) but fewer fully correct ones (698). The pipeline was tuned on clean dev PDFs only. No dev scan run was made before the freeze, so the scan path was never iterated on.

**Review rate on receipts.** Every CORD and SROIE document that produced an invoice went to review. The hand-set calibration is not the main reason: with every `low_confidence` issue ignored, 99 of 99 CORD and 346 of 346 SROIE documents would still be in review. The driver is the required-field rule, because receipts lack invoice fields. On CORD, invoice number and date are reported missing on all 99 and currency on 98. On SROIE, currency is missing on 318 of 346. Even without `missing_field`, 73 of 99 CORD and 337 of 346 SROIE documents would stay in review, mostly for `ungrounded_value` (48 and 294), and on SROIE also for totals mismatches and ambiguous dates.

### Calibration

Confidences come from hand-set coefficients, because no fit passed the sign checks (see METHOD.md). Expected calibration error is 0.018 on synthetic clean (726 fields), 0.040 on scans (682), 0.149 on CORD (123) and 0.120 on SROIE (956). On receipts the confidences are not good enough to route work on.

### What the final review found

An independent review by Claude Fable recomputed every headline above from the result files and found them right. It also measured five things the tables above do not show. The figures in this section are the reviewer's, computed from the same result files unless a probe is named; its probes ran on the live stack, build 2532a9a7c993, not the evaluated 409b088033dc.

- **Skewed scans mix up rows.** 326 of the 1724 predicted scan rows (in 21 documents) pair the description of one true row with the quantity, price and amount of another, and grounding accepts them, because both cited lines exist. The clean run has none. Document 0067, for example, stores "Journée de formation 268" with the numbers of "Sous-main 745" and was auto-approved with no issue. In a probe, one page read straight gave 8 of 8 rows right; the same page rotated 2 degrees gave 4 of 8, with the description refused on every other row (empty fields, not swapped ones). The likely cause is OCR line grouping at a slant, which puts parts of two rows on one line. That is not verified. Deskewing pages before grouping is the fix this points to.
- **The visible-text check did not carry over to unseen layouts.** On the dev runs after the fix, `suspicious_content` appeared on 3 of 60 documents. On the clean test set it appeared on 24 of 96 honest invoices. The refusals cluster by template: all 10 invoice numbers refused as `not_visible` are on t15, and 34 of the 35 refused line cells are on t17. All fields correct by test template runs from 0.188 (t17) to 0.625 (t13): t13 0.625, t14 0.438, t15 0.250, t16 0.562, t17 0.188, t18 0.312. The interval [0.302, 0.490] resamples documents and so understates how much the score depends on layout; resampling the 6 templates gives about [0.27, 0.52].
- **A confident value can still be wrong.** On clean synthetic invoices, 15 of the 27 wrong or invented header values carry confidence 0.85 or more and no issue on that field. The same count is 20 of 38 on scans, 9 of 12 on CORD and 55 of 85 on SROIE. Most of the clean ones sit in documents that went to review for another reason; only 0014 and 0143 escaped review, but even in review the reviewer is not pointed at the wrong field. The low ECE does not show this. Of the documents that skipped review, 30 of 32 clean invoices were fully right, and 0 of 6 scans.
- **The scale row is not comparable with the 0.396 above it.** Its "all fields correct 0.680" scores the 8 header fields only, with no line items, and 487 of its 727 invoices (67%) use the dev templates t01 to t12. The same file has 69 of 727 dates wrong and 15 of 72 null-truth fields filled (8 customer names, 7 subtotals).
- **Receipt throughput may be rate-limited.** CORD and SROIE recorded about 40 run rows a minute, each one or more model calls, against the 50-call ceiling.
- **Where the dev and gate files are.** The dev60 result files and the parity-gate result files (RTX PRO 6000 and DGX Spark) that HARDWARE.md and METHOD.md quote are outside the repository, in the development machine's job directory (`<job dir>/{dev60,helper,dgx}/`). The RTX PRO 6000 host report and the 4090 reliability probe report are in [`hosts/`](hosts/); no DGX Spark host report is published.

### Post-evaluation changes

Two routing-only safety fixes were applied after these runs, so the evaluated build does not have them. They change which documents go to review, not any extracted value, grounding decision, split or confidence.

- **An invoice followed by its credit note.** The number rule joined an invoice and a following credit note that quotes the invoice's number into one document. In the review's probe (run twice), the stored record was the credit note, auto-approved with no issue, and the invoice and its total were gone. Such a join now raises a warning and goes to review.
- **Refused line cells.** A line-item cell that grounding refused raised no issue, so a document could lose line data and still be auto-approved. In the evaluated scan run, 6 of 96 documents skipped review and none of the 6 was fully right. A refused line cell now raises a warning.

Recomputed offline from the same result files with the fixed routing code (nothing was re-run; extracted values are identical by construction): synthetic clean 64 of 96 (unchanged), synthetic scans 96 of 96 (was 90; documents 0016, 0067, 0087, 0089, 0178 and 0231 had refused line cells and now go to review), CORD 99 of 99 and SROIE 346 of 346 (unchanged); the scan text-only arm goes from 87 to 94 of 96, and the latency, grounding-off and second-reader-off runs are unchanged. The credit-note check fires on none of the multi-page documents in the published runs (30 clean synthetic test invoices, the 29 streams and the 1000-page file, checked on the text layer). So after these fixes, no scanned synthetic test document is auto-approved; the six that were had wrong line items (see Fable review A, I4).

### Threats to validity

- The synthetic invoices come from the generator the pipeline was developed against. Test templates are unseen layouts, but the synthetic scores are an upper bound.
- CORD has 100 receipts and four labelled fields. SROIE has three fields, Malaysian receipts, and supplier labels that often differ from the printed name: 70 of 347 supplier names score wrong, many because of an appended registration number or one OCR character.
- Run-to-run variation is measured only in small samples. The latency run repeated the first 20 synthetic test documents under the same build and arm (at concurrency 1): 1 of 160 header outcomes changed (0052 tax) and 1 document's line items changed. Three dev runs before the freeze moved per-field F1 by at most 0.018. Document 0175 above shows that one run can lose 30 rows that another run gets right.
- The runs used two hosts and, for the register re-run, a rebuilt image (build_id 2532a9a7c993 against the frozen 409b088033dc). That the rebuild changed only exception pickling and a docstring rests on the post-freeze fix report and file modification times; no diff was taken. Timings from different hosts are not comparable.
- Only the first invoice of each document is scored.

Everything below this line is rendered by `python -m eval.report` from 35 result files; no number below was typed by hand (the summary above is hand-written and cites these tables). Synthetic and real datasets are reported separately and never pooled. Every run names its model, its hardware class (see HARDWARE.md), its build and its concurrency; speeds from different hosts are not comparable. Every table shows its denominator; intervals are 95% bootstrap percentile intervals (1000 resamples over documents). Synthetic scores are an upper bound: the invoices are cleaner than real ones.

## Synthetic data (generated; templates split dev and test)

### Run comparison and ablations: synth dev

Rows are separate runs on the same samples (except a row marked as a subset retry), published runs first; the denominators are shown per row.

| Run | Model | Hardware | build_id | Harness / LLM concurrency, LLM_RPM | Provider | Reader | Arm (live config) | Documents | Success (95% CI) | All fields correct (95% CI) | Hallucination rate | Line-item F1 (all cells; legacy: description and amount only) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| synth-dev-local-none-dev-calib-20261213T080435 | Qwen/Qwen3.5-9B | not recorded in the result file (see HARDWARE.md) | not recorded | 6 / 4, LLM_RPM not recorded (default 50) | local | rapidocr per /config, not verified per page (the API reports no page engine) | baseline | n=204 INVALID: 2 duplicates | 0.990 [0.975, 1.000] | 0.593 [0.529, 0.662] (legacy) | 0.211 (4/19) | 0.930 (legacy) |

### Run comparison and ablations: synth test

Rows are separate runs on the same samples (except a row marked as a subset retry), published runs first; the denominators are shown per row.

| Run | Model | Hardware | build_id | Harness / LLM concurrency, LLM_RPM | Provider | Reader | Arm (live config) | Documents | Success (95% CI) | All fields correct (95% CI) | Hallucination rate | Line-item F1 (all cells; legacy: description and amount only) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| synth-test-local-baseline-final-20261213T120107 | Qwen/Qwen3.5-9B | not recorded in the result file (see HARDWARE.md) | 409b088033dc | 12 / 8, LLM_RPM not recorded (default 50) | local | rapidocr (no OCR page in this run) | baseline | n=96 | 1.000 [1.000, 1.000] | 0.396 [0.302, 0.490] | 0.273 (3/11) | 0.940 |
| synth-test-local-baseline-final-latency-20261213T122943 | Qwen/Qwen3.5-9B | not recorded in the result file (see HARDWARE.md) | 409b088033dc | 1 / 8, LLM_RPM not recorded (default 50) | local | rapidocr (no OCR page in this run) | baseline | n=20 | 1.000 [1.000, 1.000] | 0.350 [0.150, 0.550] | 0.250 (1/4) | 0.990 |
| synth-test-local-grounding_mode-off-no_grounding-20261213T125325 | Qwen/Qwen3.5-9B | not recorded in the result file (see HARDWARE.md) | 409b088033dc | 12 / 8, LLM_RPM not recorded (default 50) | local | rapidocr (no OCR page in this run) | grounding_mode=off | n=96 | 1.000 [1.000, 1.000] | 0.625 [0.531, 0.719] | 0.182 (2/11) | 0.970 |
| synth-test-local-second_reader-off-no_second_reader-20261213T130306 | Qwen/Qwen3.5-9B | not recorded in the result file (see HARDWARE.md) | 409b088033dc | 12 / 8, LLM_RPM not recorded (default 50) | local | rapidocr (no OCR page in this run) | second_reader=off | n=96 | 1.000 [1.000, 1.000] | 0.406 [0.312, 0.510] | 0.182 (2/11) | 0.967 |
| synth-test-local-baseline-dgx-9b-20261213T231249 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | 9cfda60336d9 | 16 / 16, LLM_RPM 120 | local | rapidocr (no OCR page in this run) | baseline | n=96 | 1.000 [1.000, 1.000] | 0.385 [0.292, 0.479] | 0.182 (2/11) | 0.982 |
| synth-test-local-baseline-dgx-9b-pool2-latency-20261214T231601 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | 9cfda60336d9 | 1 / 24, LLM_RPM 120 | local | rapidocr (no OCR page in this run) | baseline | n=20 | 1.000 [1.000, 1.000] | 0.400 [0.200, 0.600] | 0.250 (1/4) | 0.989 |
| synth-test-local-grounding_mode-off-dgx-9b-pool2-20261214T223946 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | 9cfda60336d9 | 24 / 24, LLM_RPM 120 | local | rapidocr (no OCR page in this run) | grounding_mode=off | n=96 | 1.000 [1.000, 1.000] | 0.667 [0.573, 0.760] | 0.182 (2/11) | 0.986 |
| synth-test-local-second_reader-off-dgx-9b-pool2-20261214T225159 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | 9cfda60336d9 | 24 / 24, LLM_RPM 120 | local | rapidocr (no OCR page in this run) | second_reader=off | n=96 | 1.000 [1.000, 1.000] | 0.406 [0.312, 0.500] | 0.273 (3/11) | 0.935 |
| synth-test-local-baseline-dgx-q4-20261213T225639 | qwen4-35b-a3b | DGX Spark (GB10) | 9cfda60336d9 | 8 / 4, LLM_RPM 120 | local | rapidocr (no OCR page in this run) | baseline | n=96 | 1.000 [1.000, 1.000] | 0.448 [0.344, 0.542] | 0.000 (0/11) | 0.777 |
| synth-test-local-baseline-dgx-q4-latency-20261214T073547 | qwen4-35b-a3b | DGX Spark (GB10) | 9cfda60336d9 | 1 / 4, LLM_RPM 120 | local | rapidocr (no OCR page in this run) | baseline | n=20 | 1.000 [1.000, 1.000] | 0.500 [0.300, 0.700] | 0.000 (0/4) | 0.824 |
| synth-test-local-grounding_mode-off-dgx-q4-no_grounding-20261214T092018 | qwen4-35b-a3b | DGX Spark (GB10) | 9cfda60336d9 | 8 / 4, LLM_RPM 120 | local | rapidocr (no OCR page in this run) | grounding_mode=off | n=96 | 1.000 [1.000, 1.000] | 0.635 [0.531, 0.729] | 0.000 (0/11) | 0.758 |
| synth-test-local-second_reader-off-dgx-q4-no_second_reader-20261214T095004 | qwen4-35b-a3b | DGX Spark (GB10) | 9cfda60336d9 | 8 / 4, LLM_RPM 120 | local | rapidocr (no OCR page in this run) | second_reader=off | n=96 | 1.000 [1.000, 1.000] | 0.438 [0.333, 0.542] | 0.000 (0/11) | 0.744 |

### Run comparison and ablations: synth_scan test

Rows are separate runs on the same samples (except a row marked as a subset retry), published runs first; the denominators are shown per row.

| Run | Model | Hardware | build_id | Harness / LLM concurrency, LLM_RPM | Provider | Reader | Arm (live config) | Documents | Success (95% CI) | All fields correct (95% CI) | Hallucination rate | Line-item F1 (all cells; legacy: description and amount only) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| synth_scan-test-local-baseline-final-20261213T121116 | Qwen/Qwen3.5-9B | not recorded in the result file (see HARDWARE.md) | 409b088033dc | 12 / 8, LLM_RPM not recorded (default 50) | local | rapidocr (verified on 131 OCR pages) | baseline | n=96 | 1.000 [1.000, 1.000] | 0.010 [0.000, 0.031] | 0.364 (4/11) | 0.377 |
| synth_scan-test-local-extract_send_images-never-text_only-20261213T124215 | Qwen/Qwen3.5-9B | not recorded in the result file (see HARDWARE.md) | 409b088033dc | 12 / 8, LLM_RPM not recorded (default 50) | local | rapidocr (verified on 131 OCR pages) | extract_send_images=never | n=96 | 1.000 [1.000, 1.000] | 0.021 [0.000, 0.052] | 0.273 (3/11) | 0.335 |
| synth_scan-test-local-baseline-dgx-9b-pool2-20261214T201345 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | 9cfda60336d9 | 16 / 16, LLM_RPM 120 | local | rapidocr (verified on 131 OCR pages) | baseline | n=96 | 1.000 [1.000, 1.000] | 0.000 [0.000, 0.000] | 0.364 (4/11) | 0.375 |
| synth_scan-test-local-extract_send_images-never-dgx-9b-pool2-20261214T230245 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | 9cfda60336d9 | 24 / 24, LLM_RPM 120 | local | rapidocr (verified on 131 OCR pages) | extract_send_images=never | n=96 | 1.000 [1.000, 1.000] | 0.010 [0.000, 0.042] | 0.182 (2/11) | 0.315 |
| synth_scan-test-local-baseline-dgx-q4-rerun-20261214T060356 | qwen4-35b-a3b | DGX Spark (GB10) | 9cfda60336d9 | 8 / 4, LLM_RPM 120 | local | rapidocr (verified on 101 OCR pages) | baseline | n=96 | 0.844 [0.771, 0.917] | 0.031 [0.000, 0.073] | 0.000 (0/11) | 0.172 |
| synth_scan-test-local-baseline-dgx-q4-retry-20261214T173028 | qwen4-35b-a3b | DGX Spark (GB10) | 9cfda60336d9 | 8 / 4, LLM_RPM 240 | local | rapidocr per /config, not verified per page (the API reports no page engine) | baseline | n=15 (transport retry of failed documents only: a subset, not a full run) | 0.000 [0.000, 0.000] | 0.000 [0.000, 0.000] | 0.000 (0/2) | n/a |
| synth_scan-test-local-extract_send_images-never-dgx-q4-text_only-20261214T104214 | qwen4-35b-a3b | DGX Spark (GB10) | 9cfda60336d9 | 16 / 12, LLM_RPM 240 | local | rapidocr (verified on 131 OCR pages) | extract_send_images=never | n=96 | 1.000 [1.000, 1.000] | 0.042 [0.010, 0.083] | 0.000 (0/11) | 0.255 |

### Side by side: document splitting (held-out streams)

One row per run, published runs first; the per-run sections below give the full tables. Speeds from different hosts are not comparable.

| Run | Model | Hardware | build_id | Harness / LLM concurrency, LLM_RPM | Streams | Cut points (truth) | Precision | Recall | Boundary F1 (95% CI over streams) |
|---|---|---|---|---|---|---|---|---|---|
| streams-test-local-baseline-final-4090-20261213T131221 | Qwen/Qwen3.5-9B | NVIDIA RTX 4090 (from the run label; the file does not record the host) | 409b088033dc | 12 / 8, LLM_RPM not recorded (default 50) | n=29 | 67 | 0.985 | 1.000 | 0.993 [0.977, 1.000] |
| streams-test-local-baseline-dgx-9b-pool2-20261214T211032 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | 9cfda60336d9 | 24 / 24, LLM_RPM 120 | n=29 | 67 | 0.985 | 1.000 | 0.993 [0.977, 1.000] |
| streams-test-local-baseline-dgx-q4-20261214T075359 | qwen4-35b-a3b | DGX Spark (GB10) | 9cfda60336d9 | 8 / 4, LLM_RPM 120 | n=29 | 67 | 0.985 | 1.000 | 0.993 [0.977, 1.000] |

### Side by side: register reconciliation

One row per run, published runs first; the per-run sections below give the full tables. Speeds from different hosts are not comparable.

| Run | Model | Hardware | build_id | Harness / LLM concurrency, LLM_RPM | Detected on injected mismatches (95% CI over items) | Per kind (detected of n) | False alarms |
|---|---|---|---|---|---|---|---|
| register-test-local-baseline-final-4090-harnessfix-20261213T142524 | Qwen/Qwen3.5-9B | NVIDIA RTX 4090 (from the run label; the file does not record the host) | 2532a9a7c993 | 12 / 8, LLM_RPM not recorded (default 50) | 23 of 24 = 0.958 [0.875, 1.000] | row_added 8/8, row_removed 7/8, total_changed 8/8 | 5 of 80 non-injected invoices |
| register-test-local-baseline-dgx-9b-pool2-20261214T222525 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | 9cfda60336d9 | 24 / 24, LLM_RPM 120 | 23 of 24 = 0.958 [0.875, 1.000] | row_added 8/8, row_removed 7/8, total_changed 8/8 | 5 of 80 non-injected invoices |
| register-test-local-baseline-dgx-q4-20261214T084558 | qwen4-35b-a3b | DGX Spark (GB10) | 9cfda60336d9 | 8 / 4, LLM_RPM 120 | 22 of 24 = 0.917 [0.792, 1.000] | row_added 8/8, row_removed 7/8, total_changed 7/8 | 4 of 80 non-injected invoices |

### Side by side: one 1000-page file

One row per run, published runs first; the per-run sections below give the full tables. Speeds from different hosts are not comparable.

| Run | Model | Hardware | build_id | Harness / LLM concurrency, LLM_RPM | Status / error_code | Wall s / pages per minute | Invoices produced / truth | Boundary F1 | Field accuracy | All fields correct (headers only) | Exact page range | Failures by error_code |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| scale-scale-local-baseline-final-pro6000-20261213T123128 | Qwen/Qwen3.5-9B | NVIDIA RTX PRO 6000 Blackwell (from the run label; the file does not record the host) | 409b088033dc | 12 / 8, LLM_RPM not recorded (default 50) | completed / None | 4359.294 / 13.764 | 730 / 727 | 0.998 | 0.949 | 0.680 | 0.996 | {} |
| scale-scale-local-baseline-dgx-9b-pool2-20261214T234802 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | 9cfda60336d9 | 24 / 24, LLM_RPM 120 | completed / None | 5433.180 / 11.043 | 733 / 727 | 0.996 | 0.947 | 0.680 | 0.992 | {} |
| scale-scale-local-baseline-dgx-q4-rerun-20261214T133242 | qwen4-35b-a3b | DGX Spark (GB10) | 9cfda60336d9 | 16 / 4, LLM_RPM 240 | completed_with_errors / llm_invalid_output | 14253.994 / 4.209 | 727 / 727 | 1.000 | 0.976 | 0.835 | 1.000 | {"llm_invalid_output": 2} |

### Runs

#### synth-dev-local-none-dev-calib-20261213T080435

**INVALID RUN: 2 of 204 documents were duplicates of earlier uploads (cached results, counted as failures, not timed). Delete the earlier files and rerun.** synth dev, arm baseline (derived from the recorded config) (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr per /config, not verified per page (the API reports no page engine)), provider local, flags --ocr auto --ablation none --label dev-calib, concurrency 6. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model Qwen/Qwen3.5-9B, hardware: not recorded in the result file (see HARDWARE.md); build_id not recorded; harness / LLM concurrency 6 / 4, LLM_RPM not recorded (default 50). Confidence: calibration_fitted=False (live /config). Denominator: 204 documents.

```
python -m eval.run --dataset synth --split dev --provider local --label dev-calib --concurrency 6
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 0.990 [0.975, 1.000] | n=204 documents (2 failed, kept in) |
| All fields correct (95% CI), LEGACY (its line-item part is the legacy row match) | 0.593 [0.529, 0.662] | n=204 documents |
| Hallucination rate | 0.211 | 4 of 19 fields whose truth is null; 4 of 204 documents had one |
| Sent to review (needs_review) | 0.926 | 187 of 202 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): **LEGACY line-item score, rows matched on description and amount only; quantity and unit price were not checked** | 0.973 / 0.890 / 0.930 [0.898, 0.958] | n=204 documents, 3588 truth rows, 3282 predicted rows |
| Calibration error (ECE, 10 bins) | 0.044 | n=1538 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 6 in flight | 37.164 / 103.437 | n=202 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 6 in flight | 34.003 / 60.959 | n=202 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 6 in flight | 36.836 / 103.216 | n=202 warm documents |
| Throughput (documents per minute) at concurrency 6 | 7.334 | n=202 processed documents (duplicates excluded), 6 in flight, run start to end |
| Cold documents (s): the first 6 started together | n/a | n=0 |
| Cost per document (USD) / mean tokens in, out | n/a / 6471, 1744 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 204 | 1.000 | 0.951 | 0.975 [0.959, 0.988] | 0 |
| customer_name | 204 | 0.975 | 0.975 | 0.975 [0.952, 0.992] | 1 |
| invoice_date | 204 | 0.896 | 0.887 | 0.892 [0.849, 0.931] | 0 |
| invoice_number | 204 | 0.970 | 0.956 | 0.963 [0.936, 0.985] | 0 |
| subtotal | 204 | 0.978 | 0.928 | 0.953 [0.929, 0.974] | 3 |
| supplier_name | 204 | 0.962 | 0.863 | 0.910 [0.874, 0.941] | 0 |
| tax | 204 | 1.000 | 0.930 | 0.964 [0.945, 0.982] | 0 |
| total | 204 | 1.000 | 0.926 | 0.962 [0.943, 0.978] | 0 |

Risk-coverage (n=1538 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.250 | 0.000 |
| 0.500 | 0.012 |
| 0.750 | 0.009 |
| 1.000 | 0.028 |

Failures by error_code (denominator 204 documents):

| error_code | documents |
|---|---|
| duplicate_of | 2 |

#### synth-test-local-baseline-dgx-9b-20261213T231249

synth test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (no OCR page in this run)), provider local, flags --ocr auto --ablation none --label dgx-9b, concurrency 16. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model Qwen/Qwen3.5-9B, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 16 / 16, LLM_RPM 120. Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

```
python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-9b --dataset synth --split test --concurrency 16  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=96 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.385 [0.292, 0.479] | n=96 documents |
| Hallucination rate | 0.182 | 2 of 11 fields whose truth is null; 2 of 96 documents had one |
| Sent to review (needs_review) | 0.646 | 62 of 96 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.982 / 0.982 / 0.982 [0.971, 0.991] | n=96 documents, 2167 truth rows, 2167 predicted rows |
| Calibration error (ECE, 10 bins) | 0.026 | n=726 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 16 in flight | 65.577 / 362.354 | n=80 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 16 in flight | 65.577 / 180.330 | n=80 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 16 in flight | 65.409 / 362.179 | n=80 warm documents |
| Throughput (documents per minute) at concurrency 16 | 5.620 | n=96 processed documents (duplicates excluded), 16 in flight, run start to end |
| Cold documents (s): the first 16 started together | 51.97, 49.94, 64.07, 66.25, 61.16, 48.99, 306.10, 328.95, 69.19, 310.27, 71.17, 331.69, 59.09, 63.16, 67.19, 57.96 | n=16 |
| Cost per document (USD) / mean tokens in, out | n/a / 8928, 2467 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| customer_name | 96 | 0.851 | 0.787 | 0.818 [0.739, 0.889] | 0 |
| invoice_date | 96 | 0.927 | 0.927 | 0.927 [0.875, 0.969] | 0 |
| invoice_number | 96 | 1.000 | 0.896 | 0.945 [0.909, 0.973] | 0 |
| subtotal | 96 | 0.978 | 0.989 | 0.984 [0.962, 1.000] | 2 |
| supplier_name | 96 | 0.860 | 0.771 | 0.813 [0.736, 0.885] | 0 |
| tax | 96 | 1.000 | 0.945 | 0.972 [0.943, 0.994] | 0 |
| total | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 2164 | 1.000 | 0.999 | 0.999 | 2164 predicted, 2167 truth cells |
| quantity | 2129 | 0.999 | 0.982 | 0.991 | 2131 predicted, 2167 truth cells |
| unit_price | 2164 | 0.999 | 0.999 | 0.999 | 2167 predicted, 2167 truth cells |
| amount | 2163 | 0.999 | 0.998 | 0.998 | 2166 predicted, 2167 truth cells |

Risk-coverage (n=726 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.251 | 0.000 |
| 0.500 | 0.014 |
| 0.749 | 0.026 |
| 1.000 | 0.047 |

#### synth-test-local-baseline-dgx-9b-pool2-latency-20261214T231601

synth test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (no OCR page in this run)), provider local, flags --ocr auto --ablation none --label dgx-9b-pool2-latency, concurrency 1. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model Qwen/Qwen3.5-9B, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 1 / 24, LLM_RPM 120. Confidence: calibration_fitted=False (live /config). Denominator: 20 documents.

```
python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-9b-pool2-latency --dataset synth --split test --concurrency 1 --limit 20  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=20 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.400 [0.200, 0.600] | n=20 documents |
| Hallucination rate | 0.250 | 1 of 4 fields whose truth is null; 1 of 20 documents had one |
| Sent to review (needs_review) | 0.700 | 14 of 20 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.986 / 0.991 / 0.989 [0.965, 1.000] | n=20 documents, 442 truth rows, 444 predicted rows |
| Calibration error (ECE, 10 bins) | 0.018 | n=147 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), unloaded (concurrency 1) | 46.644 / 227.775 | n=19 warm documents |
| Latency per page, warm p50 / p95 (s), unloaded (concurrency 1) | 46.644 / 113.887 | n=19 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), unloaded (concurrency 1) | 46.537 / 227.578 | n=19 warm documents |
| Throughput (documents per minute) at concurrency 1 | 0.626 | n=20 processed documents (duplicates excluded), 1 in flight, run start to end |
| Cold documents (s): the first 1 started together | 37.95 | n=1 |
| Cost per document (USD) / mean tokens in, out | n/a / 9433, 2404 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 20 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| customer_name | 20 | 0.889 | 0.842 | 0.865 [0.700, 1.000] | 0 |
| invoice_date | 20 | 0.900 | 0.900 | 0.900 [0.750, 1.000] | 0 |
| invoice_number | 20 | 1.000 | 0.900 | 0.947 [0.857, 1.000] | 0 |
| subtotal | 20 | 0.947 | 0.947 | 0.947 [0.857, 1.000] | 1 |
| supplier_name | 20 | 0.941 | 0.800 | 0.865 [0.706, 0.974] | 0 |
| tax | 20 | 1.000 | 0.833 | 0.909 [0.786, 1.000] | 0 |
| total | 20 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 442 | 0.995 | 1.000 | 0.998 | 444 predicted, 442 truth cells |
| quantity | 439 | 1.000 | 0.993 | 0.997 | 439 predicted, 442 truth cells |
| unit_price | 442 | 1.000 | 1.000 | 1.000 | 442 predicted, 442 truth cells |
| amount | 441 | 0.995 | 0.998 | 0.997 | 443 predicted, 442 truth cells |

Risk-coverage (n=147 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.252 | 0.000 |
| 0.503 | 0.014 |
| 0.748 | 0.027 |
| 1.000 | 0.041 |

#### synth-test-local-baseline-dgx-q4-20261213T225639

synth test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (no OCR page in this run)), provider local, flags --ocr auto --ablation none --label dgx-q4, concurrency 8. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model qwen4-35b-a3b, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 8 / 4, LLM_RPM 120. Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

```
python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-q4 --dataset synth --split test --concurrency 8  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=96 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.448 [0.344, 0.542] | n=96 documents |
| Hallucination rate | 0.000 | 0 of 11 fields whose truth is null; 0 of 96 documents had one |
| Sent to review (needs_review) | 0.646 | 62 of 96 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.965 / 0.650 / 0.777 [0.720, 0.830] | n=96 documents, 2167 truth rows, 1460 predicted rows |
| Calibration error (ECE, 10 bins) | 0.012 | n=736 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 8 in flight | 140.287 / 301.315 | n=88 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 8 in flight | 96.658 / 181.929 | n=88 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 8 in flight | 140.076 / 301.126 | n=88 warm documents |
| Throughput (documents per minute) at concurrency 8 | 3.173 | n=96 processed documents (duplicates excluded), 8 in flight, run start to end |
| Cold documents (s): the first 8 started together | 29.88, 57.78, 62.01, 63.94, 35.90, 33.84, 220.44, 185.18 | n=8 |
| Cost per document (USD) / mean tokens in, out | n/a / 9688, 2249 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| customer_name | 96 | 0.978 | 0.947 | 0.962 [0.923, 0.989] | 0 |
| invoice_date | 96 | 0.958 | 0.958 | 0.958 [0.917, 0.990] | 0 |
| invoice_number | 96 | 1.000 | 0.885 | 0.939 [0.903, 0.973] | 0 |
| subtotal | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| supplier_name | 96 | 1.000 | 0.938 | 0.968 [0.939, 0.989] | 0 |
| tax | 96 | 1.000 | 0.989 | 0.994 [0.983, 1.000] | 0 |
| total | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 1459 | 0.999 | 0.673 | 0.805 | 1460 predicted, 2167 truth cells |
| quantity | 1409 | 1.000 | 0.650 | 0.788 | 1409 predicted, 2167 truth cells |
| unit_price | 1459 | 1.000 | 0.673 | 0.805 | 1459 predicted, 2167 truth cells |
| amount | 1459 | 0.999 | 0.673 | 0.805 | 1460 predicted, 2167 truth cells |

Risk-coverage (n=736 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.250 | 0.000 |
| 0.500 | 0.000 |
| 0.750 | 0.004 |
| 1.000 | 0.008 |

#### synth-test-local-baseline-dgx-q4-latency-20261214T073547

synth test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (no OCR page in this run)), provider local, flags --ocr auto --ablation none --label dgx-q4-latency, concurrency 1. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model qwen4-35b-a3b, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 1 / 4, LLM_RPM 120. Confidence: calibration_fitted=False (live /config). Denominator: 20 documents.

```
python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-q4-latency --dataset synth --split test --concurrency 1 --limit 20  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=20 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.500 [0.300, 0.700] | n=20 documents |
| Hallucination rate | 0.000 | 0 of 4 fields whose truth is null; 0 of 20 documents had one |
| Sent to review (needs_review) | 0.650 | 13 of 20 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.994 / 0.704 / 0.824 [0.692, 0.949] | n=20 documents, 442 truth rows, 313 predicted rows |
| Calibration error (ECE, 10 bins) | 0.019 | n=150 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), unloaded (concurrency 1) | 27.522 / 121.542 | n=19 warm documents |
| Latency per page, warm p50 / p95 (s), unloaded (concurrency 1) | 27.522 / 60.771 | n=19 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), unloaded (concurrency 1) | 27.454 / 121.362 | n=19 warm documents |
| Throughput (documents per minute) at concurrency 1 | 1.101 | n=20 processed documents (duplicates excluded), 1 in flight, run start to end |
| Cold documents (s): the first 1 started together | 21.40 | n=1 |
| Cost per document (USD) / mean tokens in, out | n/a / 10627, 2209 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 20 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| customer_name | 20 | 1.000 | 0.947 | 0.973 [0.914, 1.000] | 0 |
| invoice_date | 20 | 0.950 | 0.950 | 0.950 [0.850, 1.000] | 0 |
| invoice_number | 20 | 1.000 | 0.900 | 0.947 [0.857, 1.000] | 0 |
| subtotal | 20 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| supplier_name | 20 | 1.000 | 0.850 | 0.919 [0.824, 1.000] | 0 |
| tax | 20 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| total | 20 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 313 | 1.000 | 0.708 | 0.829 | 313 predicted, 442 truth cells |
| quantity | 311 | 1.000 | 0.704 | 0.826 | 311 predicted, 442 truth cells |
| unit_price | 313 | 1.000 | 0.708 | 0.829 | 313 predicted, 442 truth cells |
| amount | 313 | 1.000 | 0.708 | 0.829 | 313 predicted, 442 truth cells |

Risk-coverage (n=150 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.253 | 0.000 |
| 0.500 | 0.000 |
| 0.747 | 0.000 |
| 1.000 | 0.007 |

#### synth-test-local-baseline-final-20261213T120107

synth test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (no OCR page in this run)), provider local, flags --ocr auto --ablation none --label final, concurrency 12. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model Qwen/Qwen3.5-9B, hardware: not recorded in the result file (see HARDWARE.md); build_id 409b088033dc; harness / LLM concurrency 12 / 8, LLM_RPM not recorded (default 50). Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

```
python -m eval.run --provider local --dataset synth --split test --concurrency 12 --label final
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=96 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.396 [0.302, 0.490] | n=96 documents |
| Hallucination rate | 0.273 | 3 of 11 fields whose truth is null; 3 of 96 documents had one |
| Sent to review (needs_review) | 0.667 | 64 of 96 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.940 / 0.940 / 0.940 [0.893, 0.982] | n=96 documents, 2167 truth rows, 2167 predicted rows |
| Calibration error (ECE, 10 bins) | 0.018 | n=726 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 12 in flight | 51.321 / 130.573 | n=84 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 12 in flight | 49.364 / 74.452 | n=84 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 12 in flight | 51.154 / 130.186 | n=84 warm documents |
| Throughput (documents per minute) at concurrency 12 | 9.585 | n=96 processed documents (duplicates excluded), 12 in flight, run start to end |
| Cold documents (s): the first 12 started together | 42.55, 29.57, 43.59, 41.73, 25.49, 28.57, 86.68, 115.61, 23.55, 102.20, 27.58, 97.18 | n=12 |
| Cost per document (USD) / mean tokens in, out | n/a / 9050, 2460 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| customer_name | 96 | 0.885 | 0.819 | 0.851 [0.775, 0.915] | 0 |
| invoice_date | 96 | 0.927 | 0.927 | 0.927 [0.875, 0.969] | 0 |
| invoice_number | 96 | 1.000 | 0.896 | 0.945 [0.909, 0.973] | 0 |
| subtotal | 96 | 0.968 | 0.989 | 0.978 [0.956, 0.995] | 3 |
| supplier_name | 96 | 0.918 | 0.812 | 0.862 [0.793, 0.919] | 0 |
| tax | 96 | 1.000 | 0.945 | 0.972 [0.943, 0.994] | 0 |
| total | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 2167 | 1.000 | 1.000 | 1.000 | 2167 predicted, 2167 truth cells |
| quantity | 2039 | 1.000 | 0.941 | 0.970 | 2039 predicted, 2167 truth cells |
| unit_price | 2137 | 1.000 | 0.986 | 0.993 | 2137 predicted, 2167 truth cells |
| amount | 2136 | 1.000 | 0.986 | 0.993 | 2136 predicted, 2167 truth cells |

Risk-coverage (n=726 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.251 | 0.000 |
| 0.500 | 0.014 |
| 0.749 | 0.020 |
| 1.000 | 0.037 |

#### synth-test-local-baseline-final-latency-20261213T122943

synth test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (no OCR page in this run)), provider local, flags --ocr auto --ablation none --label final-latency, concurrency 1. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model Qwen/Qwen3.5-9B, hardware: not recorded in the result file (see HARDWARE.md); build_id 409b088033dc; harness / LLM concurrency 1 / 8, LLM_RPM not recorded (default 50). Confidence: calibration_fitted=False (live /config). Denominator: 20 documents.

```
python -m eval.run --provider local --label final-4090 --dataset synth --split test --concurrency 1 --limit 20 --label final-latency
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=20 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.350 [0.150, 0.550] | n=20 documents |
| Hallucination rate | 0.250 | 1 of 4 fields whose truth is null; 1 of 20 documents had one |
| Sent to review (needs_review) | 0.700 | 14 of 20 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.989 / 0.991 / 0.990 [0.970, 1.000] | n=20 documents, 442 truth rows, 443 predicted rows |
| Calibration error (ECE, 10 bins) | 0.030 | n=148 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), unloaded (concurrency 1) | 19.802 / 83.166 | n=19 warm documents |
| Latency per page, warm p50 / p95 (s), unloaded (concurrency 1) | 19.802 / 41.583 | n=19 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), unloaded (concurrency 1) | 19.566 / 82.918 | n=19 warm documents |
| Throughput (documents per minute) at concurrency 1 | 1.609 | n=20 processed documents (duplicates excluded), 1 in flight, run start to end |
| Cold documents (s): the first 1 started together | 16.00 | n=1 |
| Cost per document (USD) / mean tokens in, out | n/a / 9724, 2408 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 20 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| customer_name | 20 | 0.882 | 0.789 | 0.833 [0.667, 0.971] | 0 |
| invoice_date | 20 | 0.900 | 0.900 | 0.900 [0.750, 1.000] | 0 |
| invoice_number | 20 | 1.000 | 0.900 | 0.947 [0.857, 1.000] | 0 |
| subtotal | 20 | 0.947 | 0.947 | 0.947 [0.857, 1.000] | 1 |
| supplier_name | 20 | 0.889 | 0.800 | 0.842 [0.667, 0.974] | 0 |
| tax | 20 | 1.000 | 0.889 | 0.941 [0.846, 1.000] | 0 |
| total | 20 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 442 | 0.998 | 1.000 | 0.999 | 443 predicted, 442 truth cells |
| quantity | 439 | 1.000 | 0.993 | 0.997 | 439 predicted, 442 truth cells |
| unit_price | 442 | 1.000 | 1.000 | 1.000 | 442 predicted, 442 truth cells |
| amount | 441 | 0.998 | 0.998 | 0.998 | 442 predicted, 442 truth cells |

Risk-coverage (n=148 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.250 | 0.000 |
| 0.500 | 0.014 |
| 0.750 | 0.036 |
| 1.000 | 0.047 |

#### synth-test-local-grounding_mode-off-dgx-9b-pool2-20261214T223946

synth test, arm grounding_mode=off (extract_send_images ocr_pages, second_reader always, grounding_mode off; reader rapidocr (no OCR page in this run)), provider local, flags --ocr auto --ablation no_grounding --label dgx-9b-pool2, concurrency 24. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model Qwen/Qwen3.5-9B, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 24 / 24, LLM_RPM 120. Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

```
python -m eval.run --dataset synth --split test --provider local --ablation no_grounding --label no_grounding --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-9b-pool2 --concurrency 24  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=96 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.667 [0.573, 0.760] | n=96 documents |
| Hallucination rate | 0.182 | 2 of 11 fields whose truth is null; 2 of 96 documents had one |
| Sent to review (needs_review) | 0.521 | 50 of 96 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.986 / 0.986 / 0.986 [0.955, 1.000] | n=96 documents, 2167 truth rows, 2167 predicted rows |
| Calibration error (ECE, 10 bins) | 0.027 | n=746 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 24 in flight | 98.893 / 326.213 | n=72 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 24 in flight | 93.233 / 162.524 | n=72 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 24 in flight | 98.628 / 326.054 | n=72 warm documents |
| Throughput (documents per minute) at concurrency 24 | 8.007 | n=96 processed documents (duplicates excluded), 24 in flight, run start to end |
| Cold documents (s): the first 24 started together | 55.16, 57.03, 60.11, 70.98, 66.22, 47.92, 265.72, 305.83, 62.96, 310.99, 53.13, 284.87, 71.98, 61.02, 64.03, 60.22, 68.95, 339.08, 281.59, 56.12, 67.12, 51.99, 288.79, 42.98 | n=24 |
| Cost per document (USD) / mean tokens in, out | n/a / 7426, 2449 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| customer_name | 96 | 0.904 | 0.904 | 0.904 [0.840, 0.957] | 0 |
| invoice_date | 96 | 0.927 | 0.927 | 0.927 [0.875, 0.969] | 0 |
| invoice_number | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| subtotal | 96 | 0.978 | 0.989 | 0.984 [0.962, 1.000] | 2 |
| supplier_name | 96 | 0.886 | 0.812 | 0.848 [0.771, 0.910] | 0 |
| tax | 96 | 1.000 | 0.956 | 0.978 [0.953, 0.995] | 0 |
| total | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 2167 | 1.000 | 1.000 | 1.000 | 2167 predicted, 2167 truth cells |
| quantity | 2137 | 0.986 | 0.986 | 0.986 | 2167 predicted, 2167 truth cells |
| unit_price | 2167 | 1.000 | 1.000 | 1.000 | 2167 predicted, 2167 truth cells |
| amount | 2167 | 1.000 | 1.000 | 1.000 | 2167 predicted, 2167 truth cells |

Risk-coverage (n=746 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.249 | 0.000 |
| 0.500 | 0.013 |
| 0.751 | 0.021 |
| 1.000 | 0.038 |

#### synth-test-local-grounding_mode-off-dgx-q4-no_grounding-20261214T092018

synth test, arm grounding_mode=off (extract_send_images ocr_pages, second_reader always, grounding_mode off; reader rapidocr (no OCR page in this run)), provider local, flags --ocr auto --ablation no_grounding --label dgx-q4-no_grounding, concurrency 8. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model qwen4-35b-a3b, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 8 / 4, LLM_RPM 120. Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

```
python -m eval.run --dataset synth --split test --provider local --ablation no_grounding --label no_grounding --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-q4-no_grounding --concurrency 8  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=96 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.635 [0.531, 0.729] | n=96 documents |
| Hallucination rate | 0.000 | 0 of 11 fields whose truth is null; 0 of 96 documents had one |
| Sent to review (needs_review) | 0.562 | 54 of 96 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 1.000 / 0.611 / 0.758 [0.714, 0.810] | n=96 documents, 2167 truth rows, 1323 predicted rows |
| Calibration error (ECE, 10 bins) | 0.023 | n=751 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 8 in flight | 120.734 / 317.303 | n=88 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 8 in flight | 96.445 / 197.672 | n=88 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 8 in flight | 120.553 / 317.056 | n=88 warm documents |
| Throughput (documents per minute) at concurrency 8 | 3.253 | n=96 processed documents (duplicates excluded), 8 in flight, run start to end |
| Cold documents (s): the first 8 started together | 84.18, 63.25, 35.09, 33.20, 62.37, 31.31, 140.38, 165.30 | n=8 |
| Cost per document (USD) / mean tokens in, out | n/a / 7410, 2218 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| customer_name | 96 | 0.979 | 0.979 | 0.979 [0.946, 1.000] | 0 |
| invoice_date | 96 | 0.958 | 0.958 | 0.958 [0.917, 0.990] | 0 |
| invoice_number | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| subtotal | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| supplier_name | 96 | 1.000 | 0.938 | 0.968 [0.939, 0.989] | 0 |
| tax | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| total | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 1323 | 1.000 | 0.611 | 0.758 | 1323 predicted, 2167 truth cells |
| quantity | 1323 | 1.000 | 0.611 | 0.758 | 1323 predicted, 2167 truth cells |
| unit_price | 1323 | 1.000 | 0.611 | 0.758 | 1323 predicted, 2167 truth cells |
| amount | 1323 | 1.000 | 0.611 | 0.758 | 1323 predicted, 2167 truth cells |

Risk-coverage (n=751 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.250 | 0.000 |
| 0.501 | 0.000 |
| 0.750 | 0.002 |
| 1.000 | 0.008 |

#### synth-test-local-grounding_mode-off-no_grounding-20261213T125325

synth test, arm grounding_mode=off (extract_send_images ocr_pages, second_reader always, grounding_mode off; reader rapidocr (no OCR page in this run)), provider local, flags --ocr auto --ablation no_grounding --label no_grounding, concurrency 12. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model Qwen/Qwen3.5-9B, hardware: not recorded in the result file (see HARDWARE.md); build_id 409b088033dc; harness / LLM concurrency 12 / 8, LLM_RPM not recorded (default 50). Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

```
python -m eval.run --dataset synth --split test --provider local --ablation no_grounding --label no_grounding --concurrency 12
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=96 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.625 [0.531, 0.719] | n=96 documents |
| Hallucination rate | 0.182 | 2 of 11 fields whose truth is null; 2 of 96 documents had one |
| Sent to review (needs_review) | 0.542 | 52 of 96 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.970 / 0.970 / 0.970 [0.929, 1.000] | n=96 documents, 2167 truth rows, 2169 predicted rows |
| Calibration error (ECE, 10 bins) | 0.027 | n=744 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 12 in flight | 39.627 / 124.686 | n=84 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 12 in flight | 37.137 / 86.444 | n=84 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 12 in flight | 39.374 / 124.564 | n=84 warm documents |
| Throughput (documents per minute) at concurrency 12 | 10.131 | n=96 processed documents (duplicates excluded), 12 in flight, run start to end |
| Cold documents (s): the first 12 started together | 18.39, 35.42, 21.35, 34.31, 25.35, 22.22, 108.56, 102.59, 26.45, 113.58, 23.36, 105.54 | n=12 |
| Cost per document (USD) / mean tokens in, out | n/a / 7426, 2452 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| customer_name | 96 | 0.883 | 0.883 | 0.883 [0.810, 0.937] | 0 |
| invoice_date | 96 | 0.917 | 0.917 | 0.917 [0.865, 0.969] | 0 |
| invoice_number | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| subtotal | 96 | 0.978 | 0.989 | 0.984 [0.962, 1.000] | 2 |
| supplier_name | 96 | 0.885 | 0.802 | 0.842 [0.765, 0.904] | 0 |
| tax | 96 | 1.000 | 0.945 | 0.972 [0.943, 0.994] | 0 |
| total | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 2167 | 0.999 | 1.000 | 1.000 | 2169 predicted, 2167 truth cells |
| quantity | 2103 | 0.970 | 0.970 | 0.970 | 2167 predicted, 2167 truth cells |
| unit_price | 2167 | 1.000 | 1.000 | 1.000 | 2167 predicted, 2167 truth cells |
| amount | 2167 | 0.999 | 1.000 | 1.000 | 2169 predicted, 2167 truth cells |

Risk-coverage (n=744 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.250 | 0.000 |
| 0.500 | 0.013 |
| 0.750 | 0.022 |
| 1.000 | 0.042 |

#### synth-test-local-second_reader-off-dgx-9b-pool2-20261214T225159

synth test, arm second_reader=off (extract_send_images ocr_pages, second_reader off, grounding_mode on; reader rapidocr (no OCR page in this run)), provider local, flags --ocr auto --ablation no_second_reader --label dgx-9b-pool2, concurrency 24. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model Qwen/Qwen3.5-9B, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 24 / 24, LLM_RPM 120. Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

```
python -m eval.run --dataset synth --split test --provider local --ablation no_second_reader --label no_second_reader --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-9b-pool2 --concurrency 24  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=96 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.406 [0.312, 0.500] | n=96 documents |
| Hallucination rate | 0.273 | 3 of 11 fields whose truth is null; 3 of 96 documents had one |
| Sent to review (needs_review) | 0.635 | 61 of 96 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.934 / 0.935 / 0.935 [0.886, 0.976] | n=96 documents, 2167 truth rows, 2169 predicted rows |
| Calibration error (ECE, 10 bins) | 0.011 | n=725 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 24 in flight | 50.177 / 326.851 | n=72 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 24 in flight | 50.177 / 160.835 | n=72 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 24 in flight | 50.009 / 326.693 | n=72 warm documents |
| Throughput (documents per minute) at concurrency 24 | 9.107 | n=96 processed documents (duplicates excluded), 24 in flight, run start to end |
| Cold documents (s): the first 24 started together | 29.33, 31.51, 34.69, 37.66, 45.19, 41.08, 253.36, 257.04, 50.48, 261.50, 52.50, 343.47, 72.56, 45.97, 50.47, 57.29, 56.34, 326.84, 265.35, 56.32, 48.35, 39.96, 310.74, 40.99 | n=24 |
| Cost per document (USD) / mean tokens in, out | n/a / 6828, 2196 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| customer_name | 96 | 0.885 | 0.819 | 0.851 [0.779, 0.917] | 0 |
| invoice_date | 96 | 0.917 | 0.917 | 0.917 [0.865, 0.969] | 0 |
| invoice_number | 96 | 1.000 | 0.885 | 0.939 [0.897, 0.973] | 0 |
| subtotal | 96 | 0.968 | 0.989 | 0.978 [0.956, 0.995] | 3 |
| supplier_name | 96 | 0.907 | 0.812 | 0.857 [0.785, 0.917] | 0 |
| tax | 96 | 1.000 | 0.934 | 0.966 [0.937, 0.989] | 0 |
| total | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 2166 | 0.999 | 1.000 | 0.999 | 2168 predicted, 2167 truth cells |
| quantity | 2027 | 1.000 | 0.935 | 0.966 | 2028 predicted, 2167 truth cells |
| unit_price | 2166 | 1.000 | 1.000 | 1.000 | 2167 predicted, 2167 truth cells |
| amount | 2165 | 0.999 | 0.999 | 0.999 | 2168 predicted, 2167 truth cells |

Risk-coverage (n=725 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.250 | 0.000 |
| 0.499 | 0.017 |
| 0.750 | 0.026 |
| 1.000 | 0.040 |

#### synth-test-local-second_reader-off-dgx-q4-no_second_reader-20261214T095004

synth test, arm second_reader=off (extract_send_images ocr_pages, second_reader off, grounding_mode on; reader rapidocr (no OCR page in this run)), provider local, flags --ocr auto --ablation no_second_reader --label dgx-q4-no_second_reader, concurrency 8. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model qwen4-35b-a3b, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 8 / 4, LLM_RPM 120. Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

```
python -m eval.run --dataset synth --split test --provider local --ablation no_second_reader --label no_second_reader --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-q4-no_second_reader --concurrency 8  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=96 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.438 [0.333, 0.542] | n=96 documents |
| Hallucination rate | 0.000 | 0 of 11 fields whose truth is null; 0 of 96 documents had one |
| Sent to review (needs_review) | 0.656 | 63 of 96 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.964 / 0.605 / 0.744 [0.684, 0.808] | n=96 documents, 2167 truth rows, 1361 predicted rows |
| Calibration error (ECE, 10 bins) | 0.047 | n=735 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 8 in flight | 108.369 / 284.862 | n=88 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 8 in flight | 82.287 / 166.210 | n=88 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 8 in flight | 108.151 / 284.585 | n=88 warm documents |
| Throughput (documents per minute) at concurrency 8 | 3.682 | n=96 processed documents (duplicates excluded), 8 in flight, run start to end |
| Cold documents (s): the first 8 started together | 22.61, 23.54, 24.67, 47.98, 45.92, 39.79, 187.09, 179.30 | n=8 |
| Cost per document (USD) / mean tokens in, out | n/a / 7460, 1883 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| customer_name | 96 | 0.978 | 0.947 | 0.962 [0.920, 0.989] | 0 |
| invoice_date | 96 | 0.938 | 0.938 | 0.938 [0.885, 0.979] | 0 |
| invoice_number | 96 | 1.000 | 0.885 | 0.939 [0.903, 0.973] | 0 |
| subtotal | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| supplier_name | 96 | 1.000 | 0.938 | 0.968 [0.939, 0.989] | 0 |
| tax | 96 | 1.000 | 0.978 | 0.989 [0.971, 1.000] | 0 |
| total | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 1361 | 1.000 | 0.628 | 0.772 | 1361 predicted, 2167 truth cells |
| quantity | 1312 | 1.000 | 0.605 | 0.754 | 1312 predicted, 2167 truth cells |
| unit_price | 1361 | 1.000 | 0.628 | 0.772 | 1361 predicted, 2167 truth cells |
| amount | 1361 | 1.000 | 0.628 | 0.772 | 1361 predicted, 2167 truth cells |

Risk-coverage (n=735 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.250 | 0.000 |
| 0.501 | 0.000 |
| 0.750 | 0.004 |
| 1.000 | 0.011 |

#### synth-test-local-second_reader-off-no_second_reader-20261213T130306

synth test, arm second_reader=off (extract_send_images ocr_pages, second_reader off, grounding_mode on; reader rapidocr (no OCR page in this run)), provider local, flags --ocr auto --ablation no_second_reader --label no_second_reader, concurrency 12. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model Qwen/Qwen3.5-9B, hardware: not recorded in the result file (see HARDWARE.md); build_id 409b088033dc; harness / LLM concurrency 12 / 8, LLM_RPM not recorded (default 50). Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

```
python -m eval.run --dataset synth --split test --provider local --ablation no_second_reader --label no_second_reader --concurrency 12
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=96 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.406 [0.312, 0.510] | n=96 documents |
| Hallucination rate | 0.182 | 2 of 11 fields whose truth is null; 2 of 96 documents had one |
| Sent to review (needs_review) | 0.646 | 62 of 96 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.966 / 0.967 / 0.967 [0.931, 0.990] | n=96 documents, 2167 truth rows, 2169 predicted rows |
| Calibration error (ECE, 10 bins) | 0.014 | n=725 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 12 in flight | 35.958 / 125.728 | n=84 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 12 in flight | 35.653 / 76.477 | n=84 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 12 in flight | 35.720 / 125.584 | n=84 warm documents |
| Throughput (documents per minute) at concurrency 12 | 10.958 | n=96 processed documents (duplicates excluded), 12 in flight, run start to end |
| Cold documents (s): the first 12 started together | 15.36, 33.65, 24.73, 24.54, 22.66, 17.59, 103.28, 116.22, 36.82, 88.74, 20.62, 99.40 | n=12 |
| Cost per document (USD) / mean tokens in, out | n/a / 6806, 2198 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |
| customer_name | 96 | 0.885 | 0.819 | 0.851 [0.775, 0.915] | 0 |
| invoice_date | 96 | 0.917 | 0.917 | 0.917 [0.865, 0.969] | 0 |
| invoice_number | 96 | 1.000 | 0.896 | 0.945 [0.909, 0.973] | 0 |
| subtotal | 96 | 0.978 | 0.989 | 0.984 [0.962, 1.000] | 2 |
| supplier_name | 96 | 0.918 | 0.812 | 0.862 [0.793, 0.919] | 0 |
| tax | 96 | 1.000 | 0.945 | 0.972 [0.943, 0.994] | 0 |
| total | 96 | 1.000 | 1.000 | 1.000 [1.000, 1.000] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 2166 | 0.999 | 1.000 | 0.999 | 2168 predicted, 2167 truth cells |
| quantity | 2097 | 1.000 | 0.968 | 0.983 | 2098 predicted, 2167 truth cells |
| unit_price | 2166 | 1.000 | 1.000 | 1.000 | 2167 predicted, 2167 truth cells |
| amount | 2165 | 0.999 | 0.999 | 0.999 | 2168 predicted, 2167 truth cells |

Risk-coverage (n=725 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.250 | 0.000 |
| 0.499 | 0.017 |
| 0.750 | 0.026 |
| 1.000 | 0.037 |

#### synth_scan-test-local-baseline-dgx-9b-pool2-20261214T201345

synth_scan test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (verified on 131 OCR pages)), provider local, flags --ocr auto --ablation none --label dgx-9b-pool2, concurrency 16. Model Qwen/Qwen3.5-9B, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 16 / 16, LLM_RPM 120. Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

```
python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-9b-pool2 --dataset synth_scan --split test --concurrency 16  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=96 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.000 [0.000, 0.000] | n=96 documents |
| Hallucination rate | 0.364 | 4 of 11 fields whose truth is null; 4 of 96 documents had one |
| Sent to review (needs_review) | 0.990 | 95 of 96 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.423 / 0.337 / 0.375 [0.288, 0.462] | n=96 documents, 2167 truth rows, 1728 predicted rows |
| Calibration error (ECE, 10 bins) | 0.036 | n=681 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 16 in flight | 109.155 / 967.987 | n=80 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 16 in flight | 109.155 / 472.563 | n=80 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 16 in flight | 108.968 / 967.829 | n=80 warm documents |
| Throughput (documents per minute) at concurrency 16 | 3.121 | n=96 processed documents (duplicates excluded), 16 in flight, run start to end |
| Cold documents (s): the first 16 started together | 68.32, 73.27, 87.34, 102.43, 79.30, 73.26, 488.26, 472.19, 84.27, 496.40, 106.40, 490.42, 81.25, 70.14, 112.47, 107.42 | n=16 |
| Cost per document (USD) / mean tokens in, out | n/a / 32439, 3483 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 96 | 0.989 | 0.958 | 0.974 [0.941, 0.995] | 0 |
| customer_name | 96 | 0.885 | 0.819 | 0.851 [0.776, 0.916] | 0 |
| invoice_date | 96 | 0.910 | 0.844 | 0.876 [0.811, 0.935] | 0 |
| invoice_number | 96 | 0.953 | 0.854 | 0.901 [0.843, 0.951] | 0 |
| subtotal | 96 | 0.910 | 0.772 | 0.835 [0.761, 0.893] | 4 |
| supplier_name | 96 | 0.963 | 0.812 | 0.881 [0.821, 0.933] | 0 |
| tax | 96 | 0.963 | 0.846 | 0.901 [0.845, 0.947] | 0 |
| total | 96 | 0.989 | 0.896 | 0.940 [0.895, 0.973] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 1482 | 0.996 | 0.684 | 0.811 | 1488 predicted, 2167 truth cells |
| quantity | 971 | 0.728 | 0.448 | 0.555 | 1334 predicted, 2167 truth cells |
| unit_price | 982 | 0.638 | 0.453 | 0.530 | 1538 predicted, 2167 truth cells |
| amount | 847 | 0.621 | 0.391 | 0.480 | 1365 predicted, 2167 truth cells |

Risk-coverage (n=681 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.250 | 0.000 |
| 0.499 | 0.009 |
| 0.750 | 0.022 |
| 1.000 | 0.054 |

#### synth_scan-test-local-baseline-dgx-q4-rerun-20261214T060356

synth_scan test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (verified on 101 OCR pages)), provider local, flags --ocr auto --ablation none --label dgx-q4-rerun, concurrency 8. Model qwen4-35b-a3b, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 8 / 4, LLM_RPM 120. Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

```
python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-q4-rerun --dataset synth_scan --split test --concurrency 8  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 0.844 [0.771, 0.917] | n=96 documents (15 failed, kept in) |
| All fields correct (95% CI) | 0.031 [0.000, 0.073] | n=96 documents |
| Hallucination rate | 0.000 | 0 of 11 fields whose truth is null; 0 of 96 documents had one |
| Sent to review (needs_review) | 0.963 | 78 of 81 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.341 / 0.115 / 0.172 [0.107, 0.239] | n=96 documents, 2167 truth rows, 730 predicted rows |
| Calibration error (ECE, 10 bins) | 0.039 | n=593 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 8 in flight | 367.704 / 1032.539 | n=88 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 8 in flight | 289.813 / 635.281 | n=88 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 8 in flight | 367.557 / 1032.373 | n=88 warm documents |
| Throughput (documents per minute) at concurrency 8 | 1.047 | n=96 processed documents (duplicates excluded), 8 in flight, run start to end |
| Cold documents (s): the first 8 started together | 81.29, 88.13, 39.24, 41.20, 59.20, 37.02, 335.79, 658.36 | n=8 |
| Cost per document (USD) / mean tokens in, out | n/a / 17204, 2164 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 96 | 0.988 | 0.823 | 0.898 [0.843, 0.945] | 0 |
| customer_name | 96 | 0.873 | 0.734 | 0.798 [0.718, 0.872] | 0 |
| invoice_date | 96 | 0.925 | 0.771 | 0.841 [0.767, 0.902] | 0 |
| invoice_number | 96 | 0.946 | 0.729 | 0.824 [0.748, 0.881] | 0 |
| subtotal | 96 | 0.921 | 0.630 | 0.748 [0.662, 0.825] | 0 |
| supplier_name | 96 | 0.932 | 0.708 | 0.805 [0.726, 0.874] | 0 |
| tax | 96 | 0.971 | 0.736 | 0.838 [0.768, 0.898] | 0 |
| total | 96 | 1.000 | 0.781 | 0.877 [0.815, 0.927] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 622 | 0.970 | 0.287 | 0.443 | 641 predicted, 2167 truth cells |
| quantity | 370 | 0.656 | 0.171 | 0.271 | 564 predicted, 2167 truth cells |
| unit_price | 380 | 0.576 | 0.175 | 0.269 | 660 predicted, 2167 truth cells |
| amount | 326 | 0.565 | 0.150 | 0.238 | 577 predicted, 2167 truth cells |

Risk-coverage (n=593 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.250 | 0.007 |
| 0.499 | 0.017 |
| 0.750 | 0.027 |
| 1.000 | 0.056 |

Failures by error_code (denominator 96 documents):

| error_code | documents |
|---|---|
| llm_unavailable | 15 |

#### synth_scan-test-local-baseline-dgx-q4-retry-20261214T173028

synth_scan test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr per /config, not verified per page (the API reports no page engine)), provider local, flags --ocr auto --ablation none --label dgx-q4-retry, concurrency 8. Model qwen4-35b-a3b, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 8 / 4, LLM_RPM 240. Confidence: calibration_fitted=False (live /config). Denominator: 15 documents.

```
python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-q4-retry --dataset synth_scan --split test --concurrency 8 --data-dir '<path>'  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 0.000 [0.000, 0.000] | n=15 documents (15 failed, kept in) |
| All fields correct (95% CI) | 0.000 [0.000, 0.000] | n=15 documents |
| Hallucination rate | 0.000 | 0 of 2 fields whose truth is null; 0 of 15 documents had one |
| Sent to review (needs_review) | n/a | 0 of 0 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | n/a / 0.000 / n/a | n=15 documents, 900 truth rows, 0 predicted rows |
| Calibration error (ECE, 10 bins) | n/a | n=0 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 8 in flight | 353.802 / 457.197 | n=7 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 8 in flight | 176.901 / 228.598 | n=7 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 8 in flight | 353.544 / 457.051 | n=7 warm documents |
| Throughput (documents per minute) at concurrency 8 | 1.285 | n=15 processed documents (duplicates excluded), 8 in flight, run start to end |
| Cold documents (s): the first 8 started together | 333.53, 180.93, 366.56, 341.66, 332.70, 367.63, 183.13, 339.79 | n=8 |
| Cost per document (USD) / mean tokens in, out | n/a / n/a, n/a | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 15 | n/a | 0.000 | n/a | 0 |
| customer_name | 15 | n/a | 0.000 | n/a | 0 |
| invoice_date | 15 | n/a | 0.000 | n/a | 0 |
| invoice_number | 15 | n/a | 0.000 | n/a | 0 |
| subtotal | 15 | n/a | 0.000 | n/a | 0 |
| supplier_name | 15 | n/a | 0.000 | n/a | 0 |
| tax | 15 | n/a | 0.000 | n/a | 0 |
| total | 15 | n/a | 0.000 | n/a | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 0 | n/a | 0.000 | n/a | 0 predicted, 900 truth cells |
| quantity | 0 | n/a | 0.000 | n/a | 0 predicted, 900 truth cells |
| unit_price | 0 | n/a | 0.000 | n/a | 0 predicted, 900 truth cells |
| amount | 0 | n/a | 0.000 | n/a | 0 predicted, 900 truth cells |

Failures by error_code (denominator 15 documents):

| error_code | documents |
|---|---|
| llm_unavailable | 15 |

#### synth_scan-test-local-baseline-final-20261213T121116

synth_scan test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (verified on 131 OCR pages)), provider local, flags --ocr auto --ablation none --label final, concurrency 12. Model Qwen/Qwen3.5-9B, hardware: not recorded in the result file (see HARDWARE.md); build_id 409b088033dc; harness / LLM concurrency 12 / 8, LLM_RPM not recorded (default 50). Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

```
python -m eval.run --provider local --dataset synth_scan --split test --concurrency 12 --label final
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=96 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.010 [0.000, 0.031] | n=96 documents |
| Hallucination rate | 0.364 | 4 of 11 fields whose truth is null; 4 of 96 documents had one |
| Sent to review (needs_review) | 0.938 | 90 of 96 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.426 / 0.339 / 0.377 [0.293, 0.467] | n=96 documents, 2167 truth rows, 1724 predicted rows |
| Calibration error (ECE, 10 bins) | 0.040 | n=682 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 12 in flight | 80.845 / 299.919 | n=84 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 12 in flight | 77.278 / 169.086 | n=84 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 12 in flight | 80.566 / 299.768 | n=84 warm documents |
| Throughput (documents per minute) at concurrency 12 | 5.460 | n=96 processed documents (duplicates excluded), 12 in flight, run start to end |
| Cold documents (s): the first 12 started together | 54.31, 51.41, 22.23, 25.41, 37.30, 20.15, 241.87, 229.80, 56.46, 236.79, 40.25, 237.93 | n=12 |
| Cost per document (USD) / mean tokens in, out | n/a / 26236, 2776 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 96 | 0.989 | 0.948 | 0.968 [0.935, 0.995] | 0 |
| customer_name | 96 | 0.888 | 0.840 | 0.863 [0.789, 0.926] | 0 |
| invoice_date | 96 | 0.911 | 0.854 | 0.882 [0.818, 0.936] | 0 |
| invoice_number | 96 | 0.953 | 0.854 | 0.901 [0.843, 0.951] | 0 |
| subtotal | 96 | 0.910 | 0.772 | 0.835 [0.761, 0.893] | 4 |
| supplier_name | 96 | 0.951 | 0.812 | 0.876 [0.816, 0.929] | 0 |
| tax | 96 | 0.962 | 0.824 | 0.888 [0.833, 0.934] | 0 |
| total | 96 | 0.989 | 0.896 | 0.940 [0.895, 0.973] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 1463 | 0.995 | 0.675 | 0.805 | 1470 predicted, 2167 truth cells |
| quantity | 974 | 0.719 | 0.449 | 0.553 | 1355 predicted, 2167 truth cells |
| unit_price | 979 | 0.637 | 0.452 | 0.529 | 1537 predicted, 2167 truth cells |
| amount | 853 | 0.615 | 0.394 | 0.480 | 1386 predicted, 2167 truth cells |

Risk-coverage (n=682 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.249 | 0.000 |
| 0.500 | 0.015 |
| 0.751 | 0.023 |
| 1.000 | 0.056 |

#### synth_scan-test-local-extract_send_images-never-dgx-9b-pool2-20261214T230245

synth_scan test, arm extract_send_images=never (extract_send_images never, second_reader always, grounding_mode on; reader rapidocr (verified on 131 OCR pages)), provider local, flags --ocr auto --ablation text_only --label dgx-9b-pool2, concurrency 24. Model Qwen/Qwen3.5-9B, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 24 / 24, LLM_RPM 120. Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

```
python -m eval.run --dataset synth_scan --split test --provider local --ablation text_only --label text_only --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-9b-pool2 --concurrency 24  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=96 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.010 [0.000, 0.042] | n=96 documents |
| Hallucination rate | 0.182 | 2 of 11 fields whose truth is null; 2 of 96 documents had one |
| Sent to review (needs_review) | 0.958 | 92 of 96 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.328 / 0.304 / 0.315 [0.241, 0.396] | n=96 documents, 2167 truth rows, 2009 predicted rows |
| Calibration error (ECE, 10 bins) | 0.088 | n=679 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 24 in flight | 95.982 / 355.089 | n=72 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 24 in flight | 93.581 / 167.118 | n=72 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 24 in flight | 95.824 / 354.842 | n=72 warm documents |
| Throughput (documents per minute) at concurrency 24 | 7.355 | n=96 processed documents (duplicates excluded), 24 in flight, run start to end |
| Cold documents (s): the first 24 started together | 43.93, 46.11, 61.04, 56.06, 95.40, 38.86, 333.99, 344.01, 52.96, 339.86, 49.23, 386.05, 78.15, 51.17, 114.40, 97.31, 61.20, 305.92, 448.33, 100.25, 55.18, 116.43, 349.93, 45.07 | n=24 |
| Cost per document (USD) / mean tokens in, out | n/a / 11318, 2594 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 96 | 0.989 | 0.958 | 0.974 [0.941, 0.995] | 0 |
| customer_name | 96 | 0.674 | 0.638 | 0.656 [0.557, 0.746] | 0 |
| invoice_date | 96 | 0.894 | 0.875 | 0.884 [0.817, 0.942] | 0 |
| invoice_number | 96 | 0.942 | 0.844 | 0.890 [0.831, 0.941] | 0 |
| subtotal | 96 | 0.844 | 0.707 | 0.769 [0.679, 0.847] | 2 |
| supplier_name | 96 | 0.692 | 0.562 | 0.621 [0.523, 0.720] | 0 |
| tax | 96 | 0.829 | 0.692 | 0.754 [0.667, 0.832] | 0 |
| total | 96 | 0.953 | 0.854 | 0.901 [0.840, 0.951] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 1766 | 0.954 | 0.815 | 0.879 | 1852 predicted, 2167 truth cells |
| quantity | 960 | 0.635 | 0.443 | 0.522 | 1513 predicted, 2167 truth cells |
| unit_price | 902 | 0.548 | 0.416 | 0.473 | 1646 predicted, 2167 truth cells |
| amount | 750 | 0.505 | 0.346 | 0.411 | 1486 predicted, 2167 truth cells |

Risk-coverage (n=679 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.250 | 0.059 |
| 0.501 | 0.085 |
| 0.750 | 0.086 |
| 1.000 | 0.144 |

#### synth_scan-test-local-extract_send_images-never-dgx-q4-text_only-20261214T104214

synth_scan test, arm extract_send_images=never (extract_send_images never, second_reader always, grounding_mode on; reader rapidocr (verified on 131 OCR pages)), provider local, flags --ocr auto --ablation text_only --label dgx-q4-text_only, concurrency 16. Model qwen4-35b-a3b, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 16 / 12, LLM_RPM 240. Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

```
python -m eval.run --dataset synth_scan --split test --provider local --ablation text_only --label text_only --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-q4-text_only --concurrency 16  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=96 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.042 [0.010, 0.083] | n=96 documents |
| Hallucination rate | 0.000 | 0 of 11 fields whose truth is null; 0 of 96 documents had one |
| Sent to review (needs_review) | 0.896 | 86 of 96 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.371 / 0.195 / 0.255 [0.183, 0.337] | n=96 documents, 2167 truth rows, 1139 predicted rows |
| Calibration error (ECE, 10 bins) | 0.079 | n=673 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 16 in flight | 72.252 / 204.977 | n=80 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 16 in flight | 67.811 / 99.961 | n=80 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 16 in flight | 71.976 / 204.846 | n=80 warm documents |
| Throughput (documents per minute) at concurrency 16 | 8.272 | n=96 processed documents (duplicates excluded), 16 in flight, run start to end |
| Cold documents (s): the first 16 started together | 43.85, 26.98, 34.79, 38.83, 47.91, 55.89, 232.46, 194.26, 68.95, 183.32, 30.88, 175.30, 31.94, 54.01, 43.83, 37.03 | n=16 |
| Cost per document (USD) / mean tokens in, out | n/a / 11106, 2367 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 96 | 0.979 | 0.958 | 0.968 [0.932, 0.995] | 0 |
| customer_name | 96 | 0.714 | 0.691 | 0.703 [0.607, 0.794] | 0 |
| invoice_date | 96 | 0.903 | 0.875 | 0.889 [0.825, 0.947] | 0 |
| invoice_number | 96 | 0.953 | 0.854 | 0.901 [0.846, 0.947] | 0 |
| subtotal | 96 | 0.900 | 0.685 | 0.778 [0.692, 0.854] | 0 |
| supplier_name | 96 | 0.762 | 0.635 | 0.693 [0.599, 0.780] | 0 |
| tax | 96 | 0.880 | 0.725 | 0.795 [0.711, 0.870] | 0 |
| total | 96 | 1.000 | 0.875 | 0.933 [0.890, 0.968] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 1029 | 0.959 | 0.475 | 0.635 | 1073 predicted, 2167 truth cells |
| quantity | 635 | 0.694 | 0.293 | 0.412 | 915 predicted, 2167 truth cells |
| unit_price | 590 | 0.593 | 0.272 | 0.373 | 995 predicted, 2167 truth cells |
| amount | 516 | 0.530 | 0.238 | 0.329 | 973 predicted, 2167 truth cells |

Risk-coverage (n=673 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.250 | 0.060 |
| 0.499 | 0.071 |
| 0.750 | 0.065 |
| 1.000 | 0.113 |

#### synth_scan-test-local-extract_send_images-never-text_only-20261213T124215

synth_scan test, arm extract_send_images=never (extract_send_images never, second_reader always, grounding_mode on; reader rapidocr (verified on 131 OCR pages)), provider local, flags --ocr auto --ablation text_only --label text_only, concurrency 12. Model Qwen/Qwen3.5-9B, hardware: not recorded in the result file (see HARDWARE.md); build_id 409b088033dc; harness / LLM concurrency 12 / 8, LLM_RPM not recorded (default 50). Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

```
python -m eval.run --dataset synth_scan --split test --provider local --ablation text_only --label text_only --concurrency 12
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=96 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.021 [0.000, 0.052] | n=96 documents |
| Hallucination rate | 0.273 | 3 of 11 fields whose truth is null; 3 of 96 documents had one |
| Sent to review (needs_review) | 0.906 | 87 of 96 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.348 / 0.322 / 0.335 [0.257, 0.412] | n=96 documents, 2167 truth rows, 2003 predicted rows |
| Calibration error (ECE, 10 bins) | 0.090 | n=682 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 12 in flight | 59.178 / 151.245 | n=84 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 12 in flight | 54.765 / 79.756 | n=84 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 12 in flight | 58.894 / 151.088 | n=84 warm documents |
| Throughput (documents per minute) at concurrency 12 | 8.776 | n=96 processed documents (duplicates excluded), 12 in flight, run start to end |
| Cold documents (s): the first 12 started together | 21.67, 27.52, 33.55, 31.89, 25.48, 18.68, 143.97, 125.98, 31.72, 122.91, 23.57, 129.91 | n=12 |
| Cost per document (USD) / mean tokens in, out | n/a / 11536, 2604 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| currency | 96 | 0.989 | 0.958 | 0.974 [0.941, 0.995] | 0 |
| customer_name | 96 | 0.678 | 0.649 | 0.663 [0.570, 0.751] | 0 |
| invoice_date | 96 | 0.892 | 0.865 | 0.878 [0.811, 0.937] | 0 |
| invoice_number | 96 | 0.942 | 0.844 | 0.890 [0.831, 0.941] | 0 |
| subtotal | 96 | 0.833 | 0.707 | 0.765 [0.679, 0.842] | 3 |
| supplier_name | 96 | 0.709 | 0.583 | 0.640 [0.546, 0.733] | 0 |
| tax | 96 | 0.831 | 0.703 | 0.762 [0.675, 0.840] | 0 |
| total | 96 | 0.942 | 0.844 | 0.890 [0.829, 0.946] | 0 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 1756 | 0.957 | 0.810 | 0.878 | 1834 predicted, 2167 truth cells |
| quantity | 992 | 0.636 | 0.458 | 0.532 | 1560 predicted, 2167 truth cells |
| unit_price | 943 | 0.555 | 0.435 | 0.488 | 1698 predicted, 2167 truth cells |
| amount | 820 | 0.528 | 0.378 | 0.441 | 1552 predicted, 2167 truth cells |

Risk-coverage (n=682 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.249 | 0.053 |
| 0.500 | 0.085 |
| 0.751 | 0.088 |
| 1.000 | 0.145 |

#### streams-test-local-baseline-dgx-9b-pool2-20261214T211032

streams test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr per /config, not verified per page (the API reports no page engine)), provider local, flags --ocr auto --ablation none --label dgx-9b-pool2, concurrency 24. streams PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model Qwen/Qwen3.5-9B, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 24 / 24, LLM_RPM 120.

Split `test` (held-out: built only from test-split invoices); 96 invoice ids recorded in the result file.

```
python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-9b-pool2 --dataset streams --split test --concurrency 24  # --run-info values and local paths left out
```

| Streams | Cut points (truth) | Precision | Recall | Boundary F1 (95% CI over streams) |
|---|---|---|---|---|
| n=29 | 67 | 0.985 | 1.000 | 0.993 [0.977, 1.000] |

#### streams-test-local-baseline-dgx-q4-20261214T075359

streams test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr per /config, not verified per page (the API reports no page engine)), provider local, flags --ocr auto --ablation none --label dgx-q4, concurrency 8. streams PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model qwen4-35b-a3b, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 8 / 4, LLM_RPM 120.

Split `test` (held-out: built only from test-split invoices); 96 invoice ids recorded in the result file.

```
python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-q4 --dataset streams --split test --concurrency 8  # --run-info values and local paths left out
```

| Streams | Cut points (truth) | Precision | Recall | Boundary F1 (95% CI over streams) |
|---|---|---|---|---|
| n=29 | 67 | 0.985 | 1.000 | 0.993 [0.977, 1.000] |

#### streams-test-local-baseline-final-4090-20261213T131221

streams test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr per /config, not verified per page (the API reports no page engine)), provider local, flags --ocr auto --ablation none --label final-4090, concurrency 12. streams PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model Qwen/Qwen3.5-9B, hardware: NVIDIA RTX 4090 (from the run label; the file does not record the host); build_id 409b088033dc; harness / LLM concurrency 12 / 8, LLM_RPM not recorded (default 50).

Split `test` (held-out: built only from test-split invoices); 96 invoice ids recorded in the result file.

```
python -m eval.run --provider local --label final-4090 --dataset streams --split test --concurrency 12
```

| Streams | Cut points (truth) | Precision | Recall | Boundary F1 (95% CI over streams) |
|---|---|---|---|---|
| n=29 | 67 | 0.985 | 1.000 | 0.993 [0.977, 1.000] |

#### register-test-local-baseline-dgx-9b-pool2-20261214T222525

register test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr per /config, not verified per page (the API reports no page engine)), provider local, flags --ocr auto --ablation none --label dgx-9b-pool2, concurrency 24. register PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model Qwen/Qwen3.5-9B, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 24 / 24, LLM_RPM 120.

Split `test` (held-out: built only from test-split invoices); 96 invoice ids recorded in the result file.

```
python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-9b-pool2 --dataset register --split test --concurrency 24  # --run-info values and local paths left out
```

Reconciliation accuracy on injected mismatches: 23 of 24 = 0.958 [0.875, 1.000]. False alarms: 5 of 80 non-injected invoices.

| Injected kind | n | Detected |
|---|---|---|
| row_added | 8 | 8 |
| row_removed | 8 | 7 |
| total_changed | 8 | 8 |

#### register-test-local-baseline-dgx-q4-20261214T084558

register test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr per /config, not verified per page (the API reports no page engine)), provider local, flags --ocr auto --ablation none --label dgx-q4, concurrency 8. register PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model qwen4-35b-a3b, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 8 / 4, LLM_RPM 120.

Split `test` (held-out: built only from test-split invoices); 96 invoice ids recorded in the result file.

```
python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-q4 --dataset register --split test --concurrency 8  # --run-info values and local paths left out
```

Reconciliation accuracy on injected mismatches: 22 of 24 = 0.917 [0.792, 1.000]. False alarms: 4 of 80 non-injected invoices.

| Injected kind | n | Detected |
|---|---|---|
| row_added | 8 | 8 |
| row_removed | 8 | 7 |
| total_changed | 8 | 7 |

#### register-test-local-baseline-final-4090-harnessfix-20261213T142524

**Re-run after a harness fix (pipeline unchanged).** The first run's client read invoice numbers from fields the reconciliation API does not return, so it scored every item as unknown; its file is under eval/results/superseded/. The re-run's build_id can differ from the other runs: the stack was rebuilt after the final runs with a post-freeze fix that does not touch extraction or reconciliation (see the summary). register test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr per /config, not verified per page (the API reports no page engine)), provider local, flags --ocr auto --ablation none --label final-4090-harnessfix, concurrency 12. register PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Model Qwen/Qwen3.5-9B, hardware: NVIDIA RTX 4090 (from the run label; the file does not record the host); build_id 2532a9a7c993; harness / LLM concurrency 12 / 8, LLM_RPM not recorded (default 50).

Split `test` (held-out: built only from test-split invoices); 96 invoice ids recorded in the result file.

```
python -m eval.run --provider local --label final-4090-harnessfix --dataset register --split test --concurrency 12
```

Reconciliation accuracy on injected mismatches: 23 of 24 = 0.958 [0.875, 1.000]. False alarms: 5 of 80 non-injected invoices.

| Injected kind | n | Detected |
|---|---|---|
| row_added | 8 | 8 |
| row_removed | 8 | 7 |
| total_changed | 8 | 8 |

#### scale-scale-local-baseline-dgx-9b-pool2-20261214T234802

scale scale, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr per /config, not verified per page (the API reports no page engine)), provider local, flags --ocr auto --ablation none --label dgx-9b-pool2, concurrency 24. Model Qwen/Qwen3.5-9B, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 24 / 24, LLM_RPM 120.

Scale test: one file of 1000 pages holding 727 fresh synthetic invoices (seed 4242, not dev or test documents); `python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-9b-pool2 --dataset scale --concurrency 24  # --run-info values and local paths left out`.

| Measure | Value | Denominator |
|---|---|---|
| File status / error_code | completed / None | 1 file |
| Wall time (s) / pages per minute | 5433.180 / 11.043 | 1000 pages |
| Documents / invoices produced | 733 / 733 | 727 truth invoices (727 matched by page range, 6 extra, 0 unplaced) |
| Boundary P / R / F1 | 0.992 / 1.000 / 0.996 | 726 cut points (no interval: one stream) |
| Field accuracy (8 scalar fields, all truth invoices) | 0.947 | 727 invoices x 8 fields; unextracted invoices count as missed |
| All fields correct | 0.680 | 727 invoices |
| Exact page range | 0.992 | 727 invoices |
| Failures by error_code | {} | file and document level |
| Peak memory (worker and OCR containers of the run's stack) | docintel-e9-worker-1 682 MiB, docintel-e9-ocr-1 3470 MiB | docker stats sampled every 5 s |

#### scale-scale-local-baseline-dgx-q4-rerun-20261214T133242

scale scale, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr per /config, not verified per page (the API reports no page engine)), provider local, flags --ocr auto --ablation none --label dgx-q4-rerun, concurrency 16. Model qwen4-35b-a3b, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 16 / 4, LLM_RPM 240.

Scale test: one file of 1000 pages holding 727 fresh synthetic invoices (seed 4242, not dev or test documents); `python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-q4-rerun --dataset scale --concurrency 16  # --run-info values and local paths left out`.

| Measure | Value | Denominator |
|---|---|---|
| File status / error_code | completed_with_errors / llm_invalid_output | 1 file |
| Wall time (s) / pages per minute | 14253.994 / 4.209 | 1000 pages |
| Documents / invoices produced | 727 / 727 | 727 truth invoices (727 matched by page range, 0 extra, 0 unplaced) |
| Boundary P / R / F1 | 1.000 / 1.000 / 1.000 | 726 cut points (no interval: one stream) |
| Field accuracy (8 scalar fields, all truth invoices) | 0.976 | 727 invoices x 8 fields; unextracted invoices count as missed |
| All fields correct | 0.835 | 727 invoices |
| Exact page range | 1.000 | 727 invoices |
| Failures by error_code | {"llm_invalid_output": 2} | file and document level |
| Peak memory (worker and OCR containers of the run's stack) | docintel-worker-1 529 MiB, docintel-ocr-1 3451 MiB | docker stats sampled every 5 s |

#### scale-scale-local-baseline-final-pro6000-20261213T123128

scale scale, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr per /config, not verified per page (the API reports no page engine)), provider local, flags --ocr auto --ablation none --label final-pro6000, concurrency 12. Model Qwen/Qwen3.5-9B, hardware: NVIDIA RTX PRO 6000 Blackwell (from the run label; the file does not record the host); build_id 409b088033dc; harness / LLM concurrency 12 / 8, LLM_RPM not recorded (default 50).

Scale test: one file of 1000 pages holding 727 fresh synthetic invoices (seed 4242, not dev or test documents); `python -m eval.run --provider local --label final-pro6000 --dataset scale --concurrency 12`.

| Measure | Value | Denominator |
|---|---|---|
| File status / error_code | completed / None | 1 file |
| Wall time (s) / pages per minute | 4359.294 / 13.764 | 1000 pages |
| Documents / invoices produced | 730 / 730 | 727 truth invoices (727 matched by page range, 3 extra, 0 unplaced) |
| Boundary P / R / F1 | 0.996 / 1.000 / 0.998 | 726 cut points (no interval: one stream) |
| Field accuracy (8 scalar fields, all truth invoices) | 0.949 | 727 invoices x 8 fields; unextracted invoices count as missed |
| All fields correct | 0.680 | 727 invoices |
| Exact page range | 0.996 | 727 invoices |
| Failures by error_code | {} | file and document level |
| Peak memory (worker and OCR containers of the run's stack) | not measured on the run host (the stack was remote; the sampler can only read the eval machine's docker) | docker stats sampled every 5 s |

## Real data (public receipts; not pooled with synthetic)

### Run comparison and ablations: cord test

Rows are separate runs on the same samples (except a row marked as a subset retry), published runs first; the denominators are shown per row.

| Run | Model | Hardware | build_id | Harness / LLM concurrency, LLM_RPM | Provider | Reader | Arm (live config) | Documents | Success (95% CI) | All fields correct (95% CI) | Hallucination rate | Line-item F1 (all cells; legacy: description and amount only) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| cord-test-local-baseline-final-4090-20261213T135538 | Qwen/Qwen3.5-9B | NVIDIA RTX 4090 (from the run label; the file does not record the host) | 409b088033dc | 12 / 8, LLM_RPM not recorded (default 50) | local | rapidocr (verified on 99 OCR pages) | baseline | n=100 | 1.000 [1.000, 1.000] | 0.200 [0.120, 0.280] | 0.081 (8/99) | 0.370 |
| cord-test-local-baseline-dgx-9b-pool2-20261214T204704 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | 9cfda60336d9 | 16 / 16, LLM_RPM 120 | local | rapidocr (verified on 100 OCR pages) | baseline | n=100 | 1.000 [1.000, 1.000] | 0.190 [0.110, 0.270] | 0.081 (8/99) | 0.362 |
| cord-test-local-baseline-dgx-q4-20261214T105407 | qwen4-35b-a3b | DGX Spark (GB10) | 9cfda60336d9 | 16 / 12, LLM_RPM 240 | local | rapidocr (verified on 89 OCR pages) | baseline | n=100 | 1.000 [1.000, 1.000] | 0.260 [0.180, 0.350] | 0.040 (4/99) | 0.419 |

### Run comparison and ablations: sroie test

Rows are separate runs on the same samples (except a row marked as a subset retry), published runs first; the denominators are shown per row.

| Run | Model | Hardware | build_id | Harness / LLM concurrency, LLM_RPM | Provider | Reader | Arm (live config) | Documents | Success (95% CI) | All fields correct (95% CI) | Hallucination rate | Line-item F1 (all cells; legacy: description and amount only) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| sroie-test-local-baseline-final-pro6000-20261213T134428 | Qwen/Qwen3.5-9B | NVIDIA RTX PRO 6000 Blackwell (from the run label; the file does not record the host) | 409b088033dc | 12 / 8, LLM_RPM not recorded (default 50) | local | rapidocr (verified on 346 OCR pages) | baseline | n=347 (3 dataset copies scored with the original's prediction) | 1.000 [1.000, 1.000] | 0.599 [0.545, 0.654] | n/a (0/0) | n/a |
| sroie-test-local-baseline-dgx-9b-pool2-20261214T205125 | Qwen/Qwen3.5-9B | DGX Spark (GB10) | 9cfda60336d9 | 16 / 16, LLM_RPM 120 | local | rapidocr (verified on 346 OCR pages) | baseline | n=347 (3 dataset copies scored with the original's prediction) | 1.000 [1.000, 1.000] | 0.597 [0.542, 0.651] | n/a (0/0) | n/a |
| sroie-test-local-baseline-dgx-q4-20261214T105814 | qwen4-35b-a3b | DGX Spark (GB10) | 9cfda60336d9 | 16 / 12, LLM_RPM 240 | local | rapidocr (verified on 344 OCR pages) | baseline | n=347 (3 dataset copies scored with the original's prediction) | 1.000 [1.000, 1.000] | 0.683 [0.634, 0.732] | n/a (0/0) | n/a |

### Runs

#### cord-test-local-baseline-dgx-9b-pool2-20261214T204704

cord test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (verified on 100 OCR pages)), provider local, flags --ocr auto --ablation none --label dgx-9b-pool2, concurrency 16. Model Qwen/Qwen3.5-9B, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 16 / 16, LLM_RPM 120. Confidence: calibration_fitted=False (live /config). Denominator: 100 documents.

```
python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-9b-pool2 --dataset cord --split test --concurrency 16  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=100 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.190 [0.110, 0.270] | n=100 documents |
| Hallucination rate | 0.081 | 8 of 99 fields whose truth is null; 8 of 100 documents had one |
| Sent to review (needs_review) | 1.000 | 100 of 100 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.379 / 0.347 / 0.362 [0.258, 0.476] | n=100 documents, 271 truth rows, 248 predicted rows |
| Calibration error (ECE, 10 bins) | 0.214 | n=127 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 16 in flight | 34.030 / 51.079 | n=84 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 16 in flight | 34.030 / 51.079 | n=84 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 16 in flight | 33.869 / 50.791 | n=84 warm documents |
| Throughput (documents per minute) at concurrency 16 | 24.265 | n=100 processed documents (duplicates excluded), 16 in flight, run start to end |
| Cold documents (s): the first 16 started together | 37.49, 30.43, 33.60, 46.61, 45.63, 50.75, 44.59, 36.68, 46.61, 41.59, 43.66, 37.53, 37.50, 34.50, 51.62, 39.66 | n=16 |
| Cost per document (USD) / mean tokens in, out | n/a / 7092, 491 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| subtotal | 100 | 0.864 | 0.585 | 0.697 [0.588, 0.790] | 6 |
| tax | 100 | 1.000 | 0.585 | 0.738 [0.596, 0.845] | 0 |
| total | 100 | 0.932 | 0.579 | 0.714 [0.626, 0.788] | 2 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 204 | 0.932 | 0.753 | 0.833 | 219 predicted, 271 truth cells |
| quantity | 120 | 0.876 | 0.506 | 0.642 | 137 predicted, 237 truth cells |
| unit_price | 21 | 0.208 | 0.313 | 0.250 | 101 predicted, 67 truth cells |
| amount | 129 | 0.759 | 0.485 | 0.592 | 170 predicted, 266 truth cells |

Risk-coverage (n=127 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.252 | 0.031 |
| 0.504 | 0.062 |
| 0.748 | 0.095 |
| 1.000 | 0.079 |

#### cord-test-local-baseline-dgx-q4-20261214T105407

cord test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (verified on 89 OCR pages)), provider local, flags --ocr auto --ablation none --label dgx-q4, concurrency 16. Model qwen4-35b-a3b, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 16 / 12, LLM_RPM 240. Confidence: calibration_fitted=False (live /config). Denominator: 100 documents.

```
python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-q4 --dataset cord --split test --concurrency 16  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=100 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.260 [0.180, 0.350] | n=100 documents |
| Hallucination rate | 0.040 | 4 of 99 fields whose truth is null; 4 of 100 documents had one |
| Sent to review (needs_review) | 1.000 | 89 of 89 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.466 / 0.380 / 0.419 [0.312, 0.512] | n=100 documents, 271 truth rows, 221 predicted rows |
| Calibration error (ECE, 10 bins) | 0.092 | n=142 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 16 in flight | 30.902 / 53.277 | n=84 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 16 in flight | 30.902 / 53.277 | n=84 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 16 in flight | 30.673 / 53.034 | n=84 warm documents |
| Throughput (documents per minute) at concurrency 16 | 26.000 | n=100 processed documents (duplicates excluded), 16 in flight, run start to end |
| Cold documents (s): the first 16 started together | 26.43, 29.36, 28.52, 36.51, 32.36, 62.50, 45.47, 44.44, 31.34, 34.46, 40.49, 43.63, 31.59, 35.64, 67.61, 36.46 | n=16 |
| Cost per document (USD) / mean tokens in, out | n/a / 6717, 688 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| subtotal | 100 | 0.941 | 0.738 | 0.828 [0.752, 0.892] | 3 |
| tax | 100 | 1.000 | 0.683 | 0.812 [0.706, 0.896] | 0 |
| total | 100 | 0.952 | 0.632 | 0.759 [0.676, 0.826] | 1 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 187 | 0.949 | 0.690 | 0.799 | 197 predicted, 271 truth cells |
| quantity | 113 | 0.890 | 0.477 | 0.621 | 127 predicted, 237 truth cells |
| unit_price | 26 | 0.634 | 0.388 | 0.481 | 41 predicted, 67 truth cells |
| amount | 132 | 0.825 | 0.496 | 0.620 | 160 predicted, 266 truth cells |

Risk-coverage (n=142 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.254 | 0.028 |
| 0.500 | 0.028 |
| 0.746 | 0.047 |
| 1.000 | 0.042 |

#### cord-test-local-baseline-final-4090-20261213T135538

cord test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (verified on 99 OCR pages)), provider local, flags --ocr auto --ablation none --label final-4090, concurrency 12. Model Qwen/Qwen3.5-9B, hardware: NVIDIA RTX 4090 (from the run label; the file does not record the host); build_id 409b088033dc; harness / LLM concurrency 12 / 8, LLM_RPM not recorded (default 50). Confidence: calibration_fitted=False (live /config). Denominator: 100 documents.

```
python -m eval.run --provider local --label final-4090 --dataset cord --split test --concurrency 12
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=100 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.200 [0.120, 0.280] | n=100 documents |
| Hallucination rate | 0.081 | 8 of 99 fields whose truth is null; 8 of 100 documents had one |
| Sent to review (needs_review) | 1.000 | 99 of 99 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | 0.393 / 0.351 / 0.370 [0.267, 0.483] | n=100 documents, 271 truth rows, 242 predicted rows |
| Calibration error (ECE, 10 bins) | 0.149 | n=123 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 12 in flight | 49.937 / 62.874 | n=88 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 12 in flight | 49.937 / 62.874 | n=88 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 12 in flight | 49.772 / 62.569 | n=88 warm documents |
| Throughput (documents per minute) at concurrency 12 | 15.642 | n=100 processed documents (duplicates excluded), 12 in flight, run start to end |
| Cold documents (s): the first 12 started together | 25.43, 26.53, 15.64, 15.61, 16.39, 32.57, 29.62, 17.38, 22.49, 19.54, 29.53, 26.49 | n=12 |
| Cost per document (USD) / mean tokens in, out | n/a / 7045, 485 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| subtotal | 100 | 0.860 | 0.569 | 0.685 [0.574, 0.785] | 6 |
| tax | 100 | 0.957 | 0.537 | 0.688 [0.542, 0.807] | 0 |
| total | 100 | 0.912 | 0.547 | 0.684 [0.586, 0.767] | 2 |

Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):

| Column | Correct | Precision | Recall | F1 | Denominator |
|---|---|---|---|---|---|
| description | 199 | 0.926 | 0.734 | 0.819 | 215 predicted, 271 truth cells |
| quantity | 116 | 0.859 | 0.489 | 0.624 | 135 predicted, 237 truth cells |
| unit_price | 22 | 0.212 | 0.328 | 0.257 | 104 predicted, 67 truth cells |
| amount | 127 | 0.751 | 0.477 | 0.584 | 169 predicted, 266 truth cells |

Risk-coverage (n=123 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.252 | 0.032 |
| 0.504 | 0.065 |
| 0.748 | 0.098 |
| 1.000 | 0.098 |

#### sroie-test-local-baseline-dgx-9b-pool2-20261214T205125

3 byte-identical copies in the dataset (0009/0012, 0075/0076, 0036/0344): the system returned each copy as duplicate_of the original's upload in this same run, so each copy is scored with the original's prediction against its own truth and is left out of the timings. sroie test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (verified on 346 OCR pages)), provider local, flags --ocr auto --ablation none --label dgx-9b-pool2, concurrency 16. Model Qwen/Qwen3.5-9B, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 16 / 16, LLM_RPM 120. Confidence: calibration_fitted=False (live /config). Denominator: 347 documents.

```
python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-9b-pool2 --dataset sroie --split test --concurrency 16  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=347 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.597 [0.542, 0.651] | n=347 documents |
| Hallucination rate | n/a | 0 of 0 fields whose truth is null; 0 of 347 documents had one |
| Sent to review (needs_review) | 1.000 | 346 of 346 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | n/a / n/a / n/a | n=0 documents, 0 truth rows, 0 predicted rows |
| Calibration error (ECE, 10 bins) | 0.111 | n=956 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 16 in flight | 45.244 / 74.890 | n=329 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 16 in flight | 45.244 / 74.890 | n=329 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 16 in flight | 45.032 / 74.713 | n=329 warm documents |
| Throughput (documents per minute) at concurrency 16 | 18.883 | n=344 processed documents (duplicates excluded), 16 in flight, run start to end |
| Cold documents (s): the first 16 started together | 56.18, 52.25, 68.35, 35.22, 58.44, 43.23, 38.14, 70.28, 36.36, 55.38, 62.24, 44.32, 45.16, 60.42, 64.37 | n=15 |
| Cost per document (USD) / mean tokens in, out | n/a / 9748, 681 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| invoice_date | 347 | 0.986 | 0.810 | 0.889 [0.862, 0.914] | 0 |
| supplier_name | 347 | 0.788 | 0.772 | 0.780 [0.736, 0.828] | 0 |
| total | 347 | 0.970 | 0.925 | 0.947 [0.926, 0.966] | 0 |

Risk-coverage (n=956 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.250 | 0.021 |
| 0.500 | 0.048 |
| 0.750 | 0.071 |
| 1.000 | 0.090 |

#### sroie-test-local-baseline-dgx-q4-20261214T105814

3 byte-identical copies in the dataset (0009/0012, 0075/0076, 0036/0344): the system returned each copy as duplicate_of the original's upload in this same run, so each copy is scored with the original's prediction against its own truth and is left out of the timings. sroie test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (verified on 344 OCR pages)), provider local, flags --ocr auto --ablation none --label dgx-q4, concurrency 16. Model qwen4-35b-a3b, hardware: DGX Spark (GB10) (LLM inference only; document pipeline on the x86 host's CPU); build_id 9cfda60336d9; harness / LLM concurrency 16 / 12, LLM_RPM 240. Confidence: calibration_fitted=False (live /config). Denominator: 347 documents.

```
python -m eval.run --provider local --fresh --data-dir '<path>' --out-dir '<path>' --label dgx-q4 --dataset sroie --split test --concurrency 16  # --run-info values and local paths left out
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=347 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.683 [0.634, 0.732] | n=347 documents |
| Hallucination rate | n/a | 0 of 0 fields whose truth is null; 0 of 347 documents had one |
| Sent to review (needs_review) | 1.000 | 344 of 344 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | n/a / n/a / n/a | n=0 documents, 0 truth rows, 0 predicted rows |
| Calibration error (ECE, 10 bins) | 0.089 | n=980 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 16 in flight | 47.518 / 69.322 | n=329 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 16 in flight | 47.518 / 69.322 | n=329 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 16 in flight | 47.250 / 68.966 | n=329 warm documents |
| Throughput (documents per minute) at concurrency 16 | 18.812 | n=344 processed documents (duplicates excluded), 16 in flight, run start to end |
| Cold documents (s): the first 16 started together | 51.13, 77.42, 66.56, 42.07, 49.08, 84.40, 45.91, 53.06, 54.04, 76.47, 56.06, 84.43, 24.82, 68.28, 76.45 | n=15 |
| Cost per document (USD) / mean tokens in, out | n/a / 8928, 1017 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| invoice_date | 347 | 0.983 | 0.853 | 0.914 [0.887, 0.936] | 0 |
| supplier_name | 347 | 0.832 | 0.816 | 0.824 [0.782, 0.862] | 0 |
| total | 347 | 0.979 | 0.957 | 0.968 [0.950, 0.983] | 0 |

Risk-coverage (n=980 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.250 | 0.004 |
| 0.500 | 0.029 |
| 0.750 | 0.050 |
| 1.000 | 0.070 |

#### sroie-test-local-baseline-final-pro6000-20261213T134428

3 byte-identical copies in the dataset (0009/0012, 0075/0076, 0036/0344): the system returned each copy as duplicate_of the original's upload in this same run, so each copy is scored with the original's prediction against its own truth and is left out of the timings. sroie test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (verified on 346 OCR pages)), provider local, flags --ocr auto --ablation none --label final-pro6000, concurrency 12. Model Qwen/Qwen3.5-9B, hardware: NVIDIA RTX PRO 6000 Blackwell (from the run label; the file does not record the host); build_id 409b088033dc; harness / LLM concurrency 12 / 8, LLM_RPM not recorded (default 50). Confidence: calibration_fitted=False (live /config). Denominator: 347 documents.

```
python -m eval.run --provider local --label final-pro6000 --dataset sroie --split test --concurrency 12
```

| Measure | Value | Denominator |
|---|---|---|
| Document success rate (95% CI) | 1.000 [1.000, 1.000] | n=347 documents (0 failed, kept in) |
| All fields correct (95% CI) | 0.599 [0.545, 0.654] | n=347 documents |
| Hallucination rate | n/a | 0 of 0 fields whose truth is null; 0 of 347 documents had one |
| Sent to review (needs_review) | 1.000 | 346 of 346 documents that produced an invoice (first invoice per document) |
| Line items P / R / F1 (F1 95% CI): a row counts only when every scored cell is right | n/a / n/a / n/a | n=0 documents, 0 truth rows, 0 predicted rows |
| Calibration error (ECE, 10 bins) | 0.120 | n=956 predicted fields with a confidence |
| Latency per document, warm p50 / p95 (s), includes queueing behind 12 in flight | 56.926 / 66.184 | n=332 warm documents |
| Latency per page, warm p50 / p95 (s), includes queueing behind 12 in flight | 56.926 / 66.184 | n=332 warm documents |
| Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), includes queueing behind 12 in flight | 56.674 / 65.899 | n=332 warm documents |
| Throughput (documents per minute) at concurrency 12 | 13.386 | n=344 processed documents (duplicates excluded), 12 in flight, run start to end |
| Cold documents (s): the first 12 started together | 17.35, 12.50, 20.37, 26.06, 16.47, 30.15, 24.89, 25.07, 21.52, 32.02, 30.00, 16.58 | n=12 |
| Cost per document (USD) / mean tokens in, out | n/a / 9817, 687 | n=0 documents with usage |

Per field (n = documents scored for the field; failed documents count as missed):

| Field | n | Precision | Recall | F1 (95% CI) | Hallucinated |
|---|---|---|---|---|---|
| invoice_date | 347 | 0.986 | 0.810 | 0.889 [0.862, 0.915] | 0 |
| supplier_name | 347 | 0.794 | 0.778 | 0.786 [0.742, 0.832] | 0 |
| total | 347 | 0.967 | 0.922 | 0.944 [0.921, 0.964] | 0 |

Risk-coverage (n=956 predicted fields; error rate among the most confident fraction kept):

| Coverage | Error rate |
|---|---|
| 0.250 | 0.025 |
| 0.500 | 0.061 |
| 0.750 | 0.078 |
| 1.000 | 0.089 |

## Superseded result files

Kept for the record and left out of every table above:

- `register-test-local-baseline-final-4090-20261213T134231.json` (run register-test-local-baseline-final-4090-20261213T134231)
- `scale-scale-local-baseline-dgx-q4-rerun-20261214T132030.json` (run scale-scale-local-baseline-dgx-q4-rerun-20261214T132030)
- `synth-test-local-second_reader-off-dgx-q4-no_second_reader-20261214T101622.json` (run synth-test-local-second_reader-off-dgx-q4-no_second_reader-20261214T101622)
- `synth_scan-test-local-baseline-dgx-9b-20261213T233003.json` (run synth_scan-test-local-baseline-dgx-9b-20261213T233003)
- `synth_scan-test-local-baseline-dgx-9b-pool-20261214T095838.json` (run synth_scan-test-local-baseline-dgx-9b-pool-20261214T095838)
- `synth_scan-test-local-baseline-dgx-9b-pool-20261214T104344.json` (run synth_scan-test-local-baseline-dgx-9b-pool-20261214T104344)
- `synth_scan-test-local-baseline-dgx-9b-rerun-20261214T055511.json` (run synth_scan-test-local-baseline-dgx-9b-rerun-20261214T055511)
- `synth_scan-test-local-baseline-dgx-q4-20261213T232703.json` (run synth_scan-test-local-baseline-dgx-q4-20261213T232703)

## Provenance

Reader and provider versions, prompt versions and the confidence coefficients each run used, as recorded in its result file.

| Run | Reader and system | Model / provider | Prompt versions | Schema versions | Confidence (live /config, then the checkout's calibration.json) |
|---|---|---|---|---|---|
| cord-test-local-baseline-dgx-9b-pool2-20261214T204704 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| cord-test-local-baseline-dgx-q4-20261214T105407 | {"blob": "ok", "db": "ok"} | qwen4-35b-a3b / local | ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| cord-test-local-baseline-final-4090-20261213T135538 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| register-test-local-baseline-dgx-9b-pool2-20261214T222525 | {"blob": "ok", "db": "ok"} | not recorded / not recorded | not recorded | not recorded | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| register-test-local-baseline-dgx-q4-20261214T084558 | {"blob": "ok", "db": "ok"} | not recorded / not recorded | not recorded | not recorded | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| register-test-local-baseline-final-4090-harnessfix-20261213T142524 | {"blob": "ok", "db": "ok"} | not recorded / not recorded | not recorded | not recorded | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| scale-scale-local-baseline-dgx-9b-pool2-20261214T234802 | {"blob": "ok", "db": "ok"} | not recorded / not recorded | not recorded | not recorded | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| scale-scale-local-baseline-dgx-q4-rerun-20261214T133242 | {"blob": "ok", "db": "ok"} | not recorded / not recorded | not recorded | not recorded | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| scale-scale-local-baseline-final-pro6000-20261213T123128 | {"blob": "ok", "db": "ok"} | not recorded / not recorded | not recorded | not recorded | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| sroie-test-local-baseline-dgx-9b-pool2-20261214T205125 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| sroie-test-local-baseline-dgx-q4-20261214T105814 | {"blob": "ok", "db": "ok"} | qwen4-35b-a3b / local | ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| sroie-test-local-baseline-final-pro6000-20261213T134428 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| streams-test-local-baseline-dgx-9b-pool2-20261214T211032 | {"blob": "ok", "db": "ok"} | not recorded / not recorded | not recorded | not recorded | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| streams-test-local-baseline-dgx-q4-20261214T075359 | {"blob": "ok", "db": "ok"} | not recorded / not recorded | not recorded | not recorded | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| streams-test-local-baseline-final-4090-20261213T131221 | {"blob": "ok", "db": "ok"} | not recorded / not recorded | not recorded | not recorded | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-dev-local-none-dev-calib-20261213T080435 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 7055bce32103, c3d6e885cf17, fa326806eab3 | not recorded | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-test-local-baseline-dgx-9b-20261213T231249 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-test-local-baseline-dgx-9b-pool2-latency-20261214T231601 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-test-local-baseline-dgx-q4-20261213T225639 | {"blob": "ok", "db": "ok"} | qwen4-35b-a3b / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-test-local-baseline-dgx-q4-latency-20261214T073547 | {"blob": "ok", "db": "ok"} | qwen4-35b-a3b / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-test-local-baseline-final-20261213T120107 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-test-local-baseline-final-latency-20261213T122943 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-test-local-grounding_mode-off-dgx-9b-pool2-20261214T223946 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-test-local-grounding_mode-off-dgx-q4-no_grounding-20261214T092018 | {"blob": "ok", "db": "ok"} | qwen4-35b-a3b / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-test-local-grounding_mode-off-no_grounding-20261213T125325 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-test-local-second_reader-off-dgx-9b-pool2-20261214T225159 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-test-local-second_reader-off-dgx-q4-no_second_reader-20261214T095004 | {"blob": "ok", "db": "ok"} | qwen4-35b-a3b / local | 095e00d6ab7c, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-test-local-second_reader-off-no_second_reader-20261213T130306 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth_scan-test-local-baseline-dgx-9b-pool2-20261214T201345 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth_scan-test-local-baseline-dgx-q4-rerun-20261214T060356 | {"blob": "ok", "db": "ok"} | qwen4-35b-a3b / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth_scan-test-local-baseline-dgx-q4-retry-20261214T173028 | {"blob": "ok", "db": "ok"} | not recorded / not recorded | not recorded | not recorded | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth_scan-test-local-baseline-final-20261213T121116 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth_scan-test-local-extract_send_images-never-dgx-9b-pool2-20261214T230245 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth_scan-test-local-extract_send_images-never-dgx-q4-text_only-20261214T104214 | {"blob": "ok", "db": "ok"} | qwen4-35b-a3b / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth_scan-test-local-extract_send_images-never-text_only-20261213T124215 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
