# Evaluation report

How the numbers are produced: [METHOD.md](METHOD.md) (datasets, metrics, protocol, threats to validity). Machine and serving settings: [HARDWARE.md](HARDWARE.md).

## Summary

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

Latency at 12 in flight includes queueing (synthetic clean p50 51.321 s per document) and is not a single-user figure. The scan run and the latency run overlapped a second copy of the stack, used to gate the DGX, on this machine's CPU (12:10 to 12:42 UTC), so those two timings may be pessimistic. SROIE throughput (13.386 per minute) comes from the PRO 6000 and is not comparable with the 4090 figures. Every throughput here sits under a ceiling: each worker starts at most 50 model calls a minute (`LLM_RPM`, default 50; neither compose file overrides it).

### Why the anomalous numbers look the way they do

**Grounding ablation.** Turning grounding off raised all fields correct from 0.396 to 0.625 on the same 96 documents (38 to 60 documents). Paired by document, the header gap is grounding: it refused 17 correct header values (10 invoice numbers marked `not_visible`, 7 customer names) and 34 correct line quantities marked `not_visible` in 13 documents (28 of them a quantity of 1 or -1). Not all of the line-item gap is grounding: in document 0175 the baseline left quantity, unit price and amount empty on 30 of 60 rows with no grounding note, while both the grounding-off and the second-reader-off runs got all 60 rows right, so those 30 rows are run-to-run variation in the model's output. It also kept 2 wrong supplier names and 64 wrong line quantities out of the data: in two credit notes (0214, 0229) the ungrounded arm stored quantities without their minus sign. It prevented no invented value on this set. All 3 hallucinations in the baseline are subtotals on invoices that print none, filled with the total (0034, 0249) or the tax (0247). Those numbers are printed on the page, so grounding accepts them. The hallucination counts (3 of 11 against 2 of 11) differ by one document, 0249, which is also right in the second-reader-off run, so that difference cannot be attributed to grounding. On clean synthetic invoices, grounding costs more correct values than it keeps wrong ones out. It earns its place where the model misreads, as on CORD.

**CORD amounts.** Subtotal, tax and total recall is about 0.55 with precision 0.86 to 0.96 because most misses are grounding refusals of wrong values. Indonesian receipts print sixty thousand as `60.000`. The extracted value was 60.0, and grounding, which reads a lone dot followed by three digits as a thousands mark, found no 60.0 on the receipt and refused it. That happened to 32 of 95 totals, 22 of 65 subtotals and 10 of 41 taxes (receipts 0000, 0002 and 0005, for example). Grounding turned a value a thousand times too small into an empty field for a reviewer. The model returned nothing for 5 totals, 5 subtotals and 6 taxes, and grounding refused a correct total once (0036, where the OCR read `40:000`). The 8 hallucinations are 6 subtotals and 2 totals where CORD labels none. This is a measured limitation on dot-thousands amounts. An earlier probe of the raw model output found the same pattern: 18 header values off by a factor of 1000 on 30 CORD validation receipts on the 4090, with an older extraction prompt ([`hosts/dgx-report.md`](hosts/dgx-report.md), gate (a) table; method in [`hosts/gate2-report.md`](hosts/gate2-report.md)).

**Synthetic scans.** Scanning drops all fields correct to 0.010, almost entirely through line items. The system predicted 1724 rows for 2167 true rows (37 documents lost 456 rows), and 734 rows were fully correct, against 2038 on the clean PDFs. Of the 80 documents whose line items were fully right on the clean PDF, 75 are not on the scan. Over-splitting explains little of the row loss: 29 scans carry an `uncertain_split` issue, but only 2 were split into two invoices, and their second invoices hold 23 rows. The other rows were dropped inside the one scored invoice; the result files do not record why each row was lost, so OCR line grouping on scans is a likely cause that this evaluation did not verify. Grounding refused line cells whose OCR text did not match: 304 amounts, 226 descriptions, 214 quantities and 137 unit prices. In the header fields the largest cause is again grounding refusing a correct value against imperfect OCR text (15 subtotals, 11 supplier names, 10 invoice numbers, 8 taxes, 7 totals). Next come OCR character errors stored as wrong values, such as the customer name "Grremwood" or invoice numbers with 8 for B and E for F. Sending no page image (the text-only arm) gave more rows (2003) but fewer fully correct ones (698). The pipeline was tuned on clean dev PDFs only. No dev scan run was made before the freeze, so the scan path was never iterated on.

**Review rate on receipts.** Every CORD and SROIE document that produced an invoice went to review. The hand-set calibration is not the main reason: with every `low_confidence` issue ignored, 99 of 99 CORD and 346 of 346 SROIE documents would still be in review. The driver is the required-field rule, because receipts lack invoice fields. On CORD, invoice number and date are reported missing on all 99 and currency on 98. On SROIE, currency is missing on 318 of 346. Even without `missing_field`, 73 of 99 CORD and 337 of 346 SROIE documents would stay in review, mostly for `ungrounded_value` (48 and 294), and on SROIE also for totals mismatches and ambiguous dates.

### Calibration

Confidences come from hand-set coefficients, because no fit passed the sign checks (see METHOD.md). Expected calibration error is 0.018 on synthetic clean (726 fields), 0.040 on scans (682), 0.149 on CORD (123) and 0.120 on SROIE (956). On receipts the confidences are not good enough to route work on.

### Hardware excluded

A DGX (GB10) running the same model on a pre-release vLLM failed the dev parity gate (line-item F1 0.933 against the 4090's 0.963 to 0.966, review rate 0.600 against 0.533 to 0.567) and ran no held-out data. The gate's tolerance (plus or minus 0.02 around the 4090's three dev runs) is tighter than the 4090's own swing on test, where one 60-row document (0175) moved line-item F1 between 0.940 and 0.967. Excluding the DGX is the conservative choice and changes no published number, but it is not evidence that the DGX is less accurate.

### What the final review found

An independent review by Claude Fable recomputed every headline above from the result files and found them right. It also measured five things the tables above do not show. The figures in this section are the reviewer's, computed from the same result files unless a probe is named; its probes ran on the live stack, build 2532a9a7c993, not the evaluated 409b088033dc.

- **Skewed scans mix up rows.** 326 of the 1724 predicted scan rows (in 21 documents) pair the description of one true row with the quantity, price and amount of another, and grounding accepts them, because both cited lines exist. The clean run has none. Document 0067, for example, stores "Journée de formation 268" with the numbers of "Sous-main 745" and was auto-approved with no issue. In a probe, one page read straight gave 8 of 8 rows right; the same page rotated 2 degrees gave 4 of 8, with the description refused on every other row (empty fields, not swapped ones). The likely cause is OCR line grouping at a slant, which puts parts of two rows on one line. That is not verified. Deskewing pages before grouping is the fix this points to.
- **The visible-text check did not carry over to unseen layouts.** On the dev runs after the fix, `suspicious_content` appeared on 3 of 60 documents. On the clean test set it appeared on 24 of 96 honest invoices. The refusals cluster by template: all 10 invoice numbers refused as `not_visible` are on t15, and 34 of the 35 refused line cells are on t17. All fields correct by test template runs from 0.188 (t17) to 0.625 (t13): t13 0.625, t14 0.438, t15 0.250, t16 0.562, t17 0.188, t18 0.312. The interval [0.302, 0.490] resamples documents and so understates how much the score depends on layout; resampling the 6 templates gives about [0.27, 0.52].
- **A confident value can still be wrong.** On clean synthetic invoices, 15 of the 27 wrong or invented header values carry confidence 0.85 or more and no issue on that field. The same count is 20 of 38 on scans, 9 of 12 on CORD and 55 of 85 on SROIE. Most of the clean ones sit in documents that went to review for another reason; only 0014 and 0143 escaped review, but even in review the reviewer is not pointed at the wrong field. The low ECE does not show this. Of the documents that skipped review, 30 of 32 clean invoices were fully right, and 0 of 6 scans.
- **The scale row is not comparable with the 0.396 above it.** Its "all fields correct 0.680" scores the 8 header fields only, with no line items, and 487 of its 727 invoices (67%) use the dev templates t01 to t12. The same file has 69 of 727 dates wrong and 15 of 72 null-truth fields filled (8 customer names, 7 subtotals).
- **Receipt throughput may be rate-limited.** CORD and SROIE recorded about 40 run rows a minute, each one or more model calls, against the 50-call ceiling.
- **Where the dev and gate files are.** The dev60 result files and the parity-gate result files (RTX PRO 6000 and DGX) that HARDWARE.md and METHOD.md quote are outside the repository, on the development machine under `~/.claude/jobs/5e111f1d/tmp/{dev60,helper,dgx}/`. The host reports that describe those runs are in [`hosts/`](hosts/).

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

Everything below this line is rendered by `python -m eval.report` from 12 result files; no number below was typed by hand (the summary above is hand-written and cites these tables). Synthetic and real datasets are reported separately and never pooled. Every table shows its denominator; intervals are 95% bootstrap percentile intervals (1000 resamples over documents). Synthetic scores are an upper bound: the invoices are cleaner than real ones.

## Synthetic data (generated; templates split dev and test)

### Run comparison and ablations: synth dev

Rows are separate runs on the same samples; the denominators are shown per row.

| Run | Provider | Reader | Arm (live config) | Documents | Success (95% CI) | All fields correct (95% CI) | Hallucination rate | Line-item F1 (all cells; legacy: description and amount only) |
|---|---|---|---|---|---|---|---|---|
| synth-dev-local-none-dev-calib-20261213T080435 | local | rapidocr per /config, not verified per page (the API reports no page engine) | baseline | n=204 INVALID: 2 duplicates | 0.990 [0.975, 1.000] | 0.593 [0.529, 0.662] (legacy) | 0.211 (4/19) | 0.930 (legacy) |

### Run comparison and ablations: synth test

Rows are separate runs on the same samples; the denominators are shown per row.

| Run | Provider | Reader | Arm (live config) | Documents | Success (95% CI) | All fields correct (95% CI) | Hallucination rate | Line-item F1 (all cells; legacy: description and amount only) |
|---|---|---|---|---|---|---|---|---|
| synth-test-local-baseline-final-20261213T120107 | local | rapidocr (no OCR page in this run) | baseline | n=96 | 1.000 [1.000, 1.000] | 0.396 [0.302, 0.490] | 0.273 (3/11) | 0.940 |
| synth-test-local-baseline-final-latency-20261213T122943 | local | rapidocr (no OCR page in this run) | baseline | n=20 | 1.000 [1.000, 1.000] | 0.350 [0.150, 0.550] | 0.250 (1/4) | 0.990 |
| synth-test-local-grounding_mode-off-no_grounding-20261213T125325 | local | rapidocr (no OCR page in this run) | grounding_mode=off | n=96 | 1.000 [1.000, 1.000] | 0.625 [0.531, 0.719] | 0.182 (2/11) | 0.970 |
| synth-test-local-second_reader-off-no_second_reader-20261213T130306 | local | rapidocr (no OCR page in this run) | second_reader=off | n=96 | 1.000 [1.000, 1.000] | 0.406 [0.312, 0.510] | 0.182 (2/11) | 0.967 |

### Run comparison and ablations: synth_scan test

Rows are separate runs on the same samples; the denominators are shown per row.

| Run | Provider | Reader | Arm (live config) | Documents | Success (95% CI) | All fields correct (95% CI) | Hallucination rate | Line-item F1 (all cells; legacy: description and amount only) |
|---|---|---|---|---|---|---|---|---|
| synth_scan-test-local-baseline-final-20261213T121116 | local | rapidocr (verified on 131 OCR pages) | baseline | n=96 | 1.000 [1.000, 1.000] | 0.010 [0.000, 0.031] | 0.364 (4/11) | 0.377 |
| synth_scan-test-local-extract_send_images-never-text_only-20261213T124215 | local | rapidocr (verified on 131 OCR pages) | extract_send_images=never | n=96 | 1.000 [1.000, 1.000] | 0.021 [0.000, 0.052] | 0.273 (3/11) | 0.335 |

### Runs

#### synth-dev-local-none-dev-calib-20261213T080435

**INVALID RUN: 2 of 204 documents were duplicates of earlier uploads (cached results, counted as failures, not timed). Delete the earlier files and rerun.** synth dev, arm baseline (derived from the recorded config) (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr per /config, not verified per page (the API reports no page engine)), provider local, flags --ocr auto --ablation none --label dev-calib, concurrency 6. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Confidence: calibration_fitted=False (live /config). Denominator: 204 documents.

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

#### synth-test-local-baseline-final-20261213T120107

synth test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (no OCR page in this run)), provider local, flags --ocr auto --ablation none --label final, concurrency 12. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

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

synth test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (no OCR page in this run)), provider local, flags --ocr auto --ablation none --label final-latency, concurrency 1. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Confidence: calibration_fitted=False (live /config). Denominator: 20 documents.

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

#### synth-test-local-grounding_mode-off-no_grounding-20261213T125325

synth test, arm grounding_mode=off (extract_send_images ocr_pages, second_reader always, grounding_mode off; reader rapidocr (no OCR page in this run)), provider local, flags --ocr auto --ablation no_grounding --label no_grounding, concurrency 12. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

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

#### synth-test-local-second_reader-off-no_second_reader-20261213T130306

synth test, arm second_reader=off (extract_send_images ocr_pages, second_reader off, grounding_mode on; reader rapidocr (no OCR page in this run)), provider local, flags --ocr auto --ablation no_second_reader --label no_second_reader, concurrency 12. synth PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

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

#### synth_scan-test-local-baseline-final-20261213T121116

synth_scan test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (verified on 131 OCR pages)), provider local, flags --ocr auto --ablation none --label final, concurrency 12. Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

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

#### synth_scan-test-local-extract_send_images-never-text_only-20261213T124215

synth_scan test, arm extract_send_images=never (extract_send_images never, second_reader always, grounding_mode on; reader rapidocr (verified on 131 OCR pages)), provider local, flags --ocr auto --ablation text_only --label text_only, concurrency 12. Confidence: calibration_fitted=False (live /config). Denominator: 96 documents.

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

#### streams-test-local-baseline-final-4090-20261213T131221

streams test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr per /config, not verified per page (the API reports no page engine)), provider local, flags --ocr auto --ablation none --label final-4090, concurrency 12. streams PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only.

Split `test` (held-out: built only from test-split invoices); 96 invoice ids recorded in the result file.

```
python -m eval.run --provider local --label final-4090 --dataset streams --split test --concurrency 12
```

| Streams | Cut points (truth) | Precision | Recall | Boundary F1 (95% CI over streams) |
|---|---|---|---|---|
| n=29 | 67 | 0.985 | 1.000 | 0.993 [0.977, 1.000] |

#### register-test-local-baseline-final-4090-harnessfix-20261213T142524

**Re-run after a harness fix (pipeline unchanged).** The first run's client read invoice numbers from fields the reconciliation API does not return, so it scored every item as unknown; its file is under eval/results/superseded/. The re-run's build_id can differ from the other runs: the stack was rebuilt after the final runs with a post-freeze fix that does not touch extraction or reconciliation (see the summary). register test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr per /config, not verified per page (the API reports no page engine)), provider local, flags --ocr auto --ablation none --label final-4090-harnessfix, concurrency 12. register PDFs are born-digital (text-layer pages), so with extract_send_images=ocr_pages text-layer pages send no image: on them this arm is text only. build_id 2532a9a7c993.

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

#### scale-scale-local-baseline-final-pro6000-20261213T123128

scale scale, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr per /config, not verified per page (the API reports no page engine)), provider local, flags --ocr auto --ablation none --label final-pro6000, concurrency 12.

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

Rows are separate runs on the same samples; the denominators are shown per row.

| Run | Provider | Reader | Arm (live config) | Documents | Success (95% CI) | All fields correct (95% CI) | Hallucination rate | Line-item F1 (all cells; legacy: description and amount only) |
|---|---|---|---|---|---|---|---|---|
| cord-test-local-baseline-final-4090-20261213T135538 | local | rapidocr (verified on 99 OCR pages) | baseline | n=100 | 1.000 [1.000, 1.000] | 0.200 [0.120, 0.280] | 0.081 (8/99) | 0.370 |

### Run comparison and ablations: sroie test

Rows are separate runs on the same samples; the denominators are shown per row.

| Run | Provider | Reader | Arm (live config) | Documents | Success (95% CI) | All fields correct (95% CI) | Hallucination rate | Line-item F1 (all cells; legacy: description and amount only) |
|---|---|---|---|---|---|---|---|---|
| sroie-test-local-baseline-final-pro6000-20261213T134428 | local | rapidocr (verified on 346 OCR pages) | baseline | n=347 (3 dataset copies scored with the original's prediction) | 1.000 [1.000, 1.000] | 0.599 [0.545, 0.654] | n/a (0/0) | n/a |

### Runs

#### cord-test-local-baseline-final-4090-20261213T135538

cord test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (verified on 99 OCR pages)), provider local, flags --ocr auto --ablation none --label final-4090, concurrency 12. Confidence: calibration_fitted=False (live /config). Denominator: 100 documents.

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

#### sroie-test-local-baseline-final-pro6000-20261213T134428

3 byte-identical copies in the dataset (0009/0012, 0075/0076, 0036/0344): the system returned each copy as duplicate_of the original's upload in this same run, so each copy is scored with the original's prediction against its own truth and is left out of the timings. sroie test, arm baseline (extract_send_images ocr_pages, second_reader always, grounding_mode on; reader rapidocr (verified on 346 OCR pages)), provider local, flags --ocr auto --ablation none --label final-pro6000, concurrency 12. Confidence: calibration_fitted=False (live /config). Denominator: 347 documents.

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

## Provenance

Reader and provider versions, prompt versions and the confidence coefficients each run used, as recorded in its result file.

| Run | Reader and system | Model / provider | Prompt versions | Schema versions | Confidence (live /config, then the checkout's calibration.json) |
|---|---|---|---|---|---|
| cord-test-local-baseline-final-4090-20261213T135538 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| register-test-local-baseline-final-4090-harnessfix-20261213T142524 | {"blob": "ok", "db": "ok"} | not recorded / not recorded | not recorded | not recorded | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| scale-scale-local-baseline-final-pro6000-20261213T123128 | {"blob": "ok", "db": "ok"} | not recorded / not recorded | not recorded | not recorded | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| sroie-test-local-baseline-final-pro6000-20261213T134428 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| streams-test-local-baseline-final-4090-20261213T131221 | {"blob": "ok", "db": "ok"} | not recorded / not recorded | not recorded | not recorded | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-dev-local-none-dev-calib-20261213T080435 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 7055bce32103, c3d6e885cf17, fa326806eab3 | not recorded | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-test-local-baseline-final-20261213T120107 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-test-local-baseline-final-latency-20261213T122943 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-test-local-grounding_mode-off-no_grounding-20261213T125325 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth-test-local-second_reader-off-no_second_reader-20261213T130306 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth_scan-test-local-baseline-final-20261213T121116 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
| synth_scan-test-local-extract_send_images-never-text_only-20261213T124215 | {"blob": "ok", "db": "ok"} | Qwen/Qwen3.5-9B / local | 095e00d6ab7c, ba0439729dd9, c9b99fe2b0e6 | 1 | calibration_fitted=False (live /config); checkout file hand-set (not fitted): bias=-1.000, grounded_exact=2.200, grounded_fuzzy=1.000, inferred=-1.500, ocr_conf=1.500, agree=1.600, disagree=-2.500, arith_ok=1.400, arith_fail=-2.500, source_text_layer=0.600, source_sheet=2.000, ambiguous=-1.500, ocr_conf_neutral=0.850 |
