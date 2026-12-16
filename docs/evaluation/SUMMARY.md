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
