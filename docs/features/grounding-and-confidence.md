# Grounding and confidence

Status: built. The worker runs these stages on every extraction (`verify`, `ground`, `repair`, `score` in workflow `process_document`), and the results go into each invoice's `field_meta`: confidence, source, evidence boxes, the model's raw text, the signals, the rejected candidate with its reason, and notes.

## What it does for you

The system does not trust the model. Every value it shows must be printed on the page, on the lines the model cited, and code checks that. A value that fails the check is removed (set to null) and kept aside with the reason, so the review screen can show "the model said X, but X is not on the cited line". Each field also gets a confidence between 0 and 1 from signals the code can verify, and fields under the review threshold send the invoice to a person.

## Grounding

For each non-null value, the cited line IDs must exist, and the value must be found in those lines and nowhere else:

| Field kind | Found when |
|---|---|
| Amounts | A number on a cited line equals the value to 2 decimals. The parser reads `1,234.56`, `1.234,56`, `1 234,56`, Indian `1,23,456.00`, `(45.00)` and trailing minus as accounting negatives, and ignores percentages. A lone separator followed by exactly three digits is a thousands mark |
| Dates | A date on a cited line equals the value. Numeric, ISO and month-name forms in English, German and French are read. Dotted dates (`02.07.2025`) are day-first, as everywhere they are printed. `03/04/2026` grounds under either reading; the document then settles the order (below) |
| Text (number, supplier, customer, descriptions) | Exact match on whole words after Unicode and case normalization. Otherwise a fuzzy match of at least 90 that tolerates typical OCR confusions (`O`/`0`, `I`/`1`, `S`/`5`) and dropped spaces. An invoice number must not stop inside a longer identifier: `INV-100` does not match `INV-100/2026` |
| Currency | An ISO code printed on the line grounds exactly. A bare symbol is mapped (`€` to EUR, `£` to GBP, `₹` to INR, `$` to USD) and marked `inferred`. When another line states the same ISO code as the document's currency ("All amounts in USD.", "Currency: EUR", "Alle Beträge in EUR", "Montants en EUR", also wrapped onto the next line) or a total line prints it, that line joins the evidence and the currency grounds exactly. A conversion, payment-option or account line ("Approx. USD 910.00", "We also accept USD", "USD account") never counts; otherwise the currency stays `inferred`, capped at 0.60. `US$`, `CA$`, `AU$` and `HK$` count as explicit. `¥` and `kr` alone stay empty |

The result records the status (`exact`, `fuzzy`, `inferred`, `ungrounded`, `absent`), the matched boxes for the evidence overlay, and the mean OCR confidence of the matched spans. Line items are grounded cell by cell; a row whose description and amount both fail is dropped.

Grounding proves the text exists on the page. It does not prove it is the right text (the model could cite the due date as the invoice date). The second reader and the arithmetic checks cover part of that gap.

A cited line ID that does not exist rejects only that field (reason `unknown_line`); the rest of the extraction is kept.

**Day and month order.** An all-numeric date such as `03/11/2025` reads two ways. After grounding, the rest of the document is checked for cues that cannot be something else. A cue date is a `/` or `-` date in the issue date's own format (same separator, same year digits: a phone number `12-34-56` or a SKU `05-14-22` is not one) on a date-labelled line (the label may sit on the line above, as in column layouts). Cues: (a) such a date with a part over 12; (b) the labelled due date (Due, Fällig, Échéance, Payable by) is on or after the issue date under exactly one reading; (c) a printed payment term ("within 30 days", "Net 30", "30 Tage", "30 jours") equals due date minus issue date under exactly one reading. Every cue that fires must agree. When they back the value's reading, `ambiguous_date` becomes `date_order_dmy` or `date_order_mdy`. When they back the other reading, the value is taken in that reading only if the second reader read it so too (the extractor alone misread it); a date both readers read the same way is never flipped: it keeps `ambiguous_date`, gets the note `date_cue_dmy|mdy` and is capped at 0.60, so a person decides. No cue: `ambiguous_date`, capped at 0.60. Dotted, ISO and month-name dates have one reading and take no part. On the 48 ambiguous dates of the synthetic dev split the cues point to the printed truth on 48 of 48 (none to the wrong reading); on that run both readers had read every one of them the same way, so the 27 read correctly are confirmed and the 21 US dates read day-first are kept, flagged and sent to review, not corrected.

## Visible-text check

A PDF's text layer can say something other than what the page shows: a font's ToUnicode map can turn a drawn "100.00" into "900.00" in the text the model reads. So every value grounded on a text-layer page is checked against the page image. The worker crops each cited line from the stored page PNG (with a margin; never the whole page: RapidOCR on a whole 300 DPI page split `13 192,49` into `13 192, 49` or dropped a digit group, and nulled 9 honest values on the dev run), stacks the crops into one strip per document, and sends the strip to the OCR service once with rotation off. The OCR text is mapped back to the cited line IDs, two kinds of reader noise inside a number are tidied (a space after the decimal mark, `646, 11`; a junk mark for a thin-space grouper, `116~742`; never a digit), and grounding runs again on it. If both readings find the value, it stays. If the image does not show it, the value is nulled with reason `not_visible`, the invoice gets a `suspicious_content` warning and goes to review. Line-item cells are checked the same way. A `not_visible` value is never sent to repair, and a value that repair finds is checked against the image too.

## Second reader and repair

The second reader is an independent, text-only LLM call that reads the eight header fields again with its own prompt. Its answers never replace values; they only feed agreement into confidence. If it fails (refused, invalid, or the model unavailable through every retry), agreement is "not run" for every field and the document goes on with its extraction. `SECOND_READER` sets when it runs: `always` (default), `on_doubt` (only when a value failed grounding or an arithmetic check fails) or `off`. It is its own checkpointed step: its answer is stored before grounding starts, so a retry of a later stage never calls the model again. Agreement compares two values only: when either side is empty the field has no second opinion (as if the reader had not run, 0.96 for an exact text-layer match), and only two values that differ after normalization count as disagreement (0.69 for the same match, under the 0.85 review threshold). With agreement it scores 0.99. The second reader's answer opens with `document_type`, then the fields, as the extractor's does: with the eight fields as the top-level object the local model answered every field null on about half the documents (greedy decoding committed to `null` on the first field and kept it).

Repair re-asks the extract prompt for one field at a time, for fields that failed grounding or amounts that fail arithmetic. At most three fields per document, error-level fields first, never line items. A repaired value is kept only if it grounds. A repair call that cannot be had (the model unavailable through every retry) leaves its fields null with the note `repair_failed`; the rest of the extraction is stored. The calls that answered in a failed attempt are still recorded with their usage.

## Confidence

Each field's confidence is a logistic function of these signals, identical for the cloud and local models:

| Signal | Source |
|---|---|
| Grounding | exact, fuzzy or inferred |
| Reader confidence | mean OCR confidence of the matched spans; 1.0 for a text layer or spreadsheet cell |
| Second reader | agrees, disagrees, or not run |
| Arithmetic | the field passes or fails the checks it takes part in (line totals, sum of lines, subtotal plus tax) |
| Source | text layer, OCR or spreadsheet |
| Ambiguity | an ambiguous date |

A null value scores 0. An inferred currency and an unsettled ambiguous date are capped at 0.60. A line item whose quantity times unit price misses its amount (beyond 0.02) gets `confidence` 0.5 and the note `arith_fail` in its `meta`: each of its cells may ground (a description ending in a number read as the quantity), so grounding alone never vouches for it, and validation raises `line_amount_mismatch`. The model's token probabilities and any self-reported confidence are deliberately not used.

The coefficients live in `calibration.json`. Today they are set by hand (`"fitted": false`). `make calibrate` fits them by logistic regression on the synthetic development split once evaluation runs exist (`eval/README.md`). The OCR reader's confidence counts only for RapidOCR; for the VL reader, whose confidence is a constant, a neutral value is used instead.

## Limits and caveats

- A currency read from a bare symbol (`€`) is `inferred` and capped at 0.60 (spec §7.2) unless another line states the ISO code as the document's currency or a total line prints it; every one of the 204 synthetic dev documents has such a line.
- The date cues need a labelled due date or a labelled date with a part over 12; date labels are English, German, French and Dutch. A text value never carries the prompt's column separator: a ` | ` the model copies into a name or description is stored as one space.
- `GROUNDING_MODE=off` (evaluation only, with `EVAL_MODE=true`) records grounding but keeps every value (note `grounding_off`), and skips repair and the visible-text check, so the no-grounding ablation measures the model alone.

- Hidden text can still reach the model's prompt; the visible-text check stops it from reaching a stored value. The check reads crops with the OCR service, so an OCR misreading of a genuine value also nulls it (and sends the invoice to review): a false alarm, never a wrong stored value.
- The check's OCR calls run inside the document workflows (queue `llm`) and share the worker's per-process OCR gate of 4 with page acquisition (`pipeline/limits.py`); the OCR service answers 503 when it is full, and the stage retries.
- On CORD receipts, which print `60.000` for sixty thousand, a unit price read 1000 times too small could still pass grounding in a model-server probe. The same error in an amount was caught.
- Grounded money values come back as `Decimal` exactly as printed (`Total 12.3456` stays 12.3456; the database column keeps four decimals), and line-item cells take the grounded value, never the model's float.
- Accuracy and calibration figures are in [`docs/evaluation/REPORT.md`](../evaluation/REPORT.md); the dev-split figures quoted above are earlier runs on the development data.

## Where the code lives

- `services/core/src/docintel/pipeline/ground.py`: number, date, text and currency grounding, plus the normalizers shared with search and duplicates.
- `services/core/src/docintel/pipeline/verify.py`: second reader and repair.
- `services/core/src/docintel/pipeline/visible.py`: the visible-text strip (crop, stack, map back).
- `services/core/src/docintel/pipeline/document.py`: the order of the stages and `field_meta`.
- `services/core/src/docintel/pipeline/confidence.py` and `calibration.json`: signals and scoring.
- `services/core/src/docintel/validation/arith.py`: the arithmetic checks.
- `eval/calibrate.py`: fitting the coefficients.

## How it is tested

`services/core/tests/unit/test_ground.py` is the largest suite in the core: number formats from several locales, accounting negatives, dates, OCR confusions, identifier boundaries, currency symbols, line-item dropping. `test_confidence.py` covers the signals, agreement, the arithmetic rules, the inferred cap and scoring. Both run in well under a second with no services. `tests/unit/test_persist.py` checks the strip: one crop per cited line even when most of a page is cited, the reader-noise tidy, OCR spans landing back on the right line IDs, the currency re-grounded only from a currency statement (never a conversion, payment-option or account line), the date settled only when the second reader backs the cue (never flipped against both readers), the column separator kept out of stored values, and the capped line item. `test_ground.py` also covers the day/month resolver (each cue, a phone number, a SKU, an order date, a due label on the line above, "Netto 1.190,00", contradicting cues: all left ambiguous; dotted dates left alone). `tests/integration/test_pipeline.py` runs the stages end to end: a value the model invented is nulled, a cited line that does not exist nulls one field, `SECOND_READER=on_doubt` reads only doubtful documents, a page image that shows another total nulls it as `not_visible`, (with the real parser and OCR containers) a PDF whose ToUnicode map lies has its value nulled, a `$` currency with `USD` printed elsewhere is stored exact, a `03/11/2026` both readers read day-first against the document's cues is kept, flagged and capped, and a second reader or repair that fails on every attempt leaves the document completed.
