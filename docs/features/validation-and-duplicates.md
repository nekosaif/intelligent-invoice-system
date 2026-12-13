# Validation and duplicates

Status: built. The rules run in the worker on every extraction (stage `validate`), which decides whether an invoice is approved automatically or sent to review, and again whenever a reviewer corrects an invoice through the API.

## What it does for you

Every invoice gets a list of issues: missing fields, numbers that do not add up, odd dates, low confidence, values the page does not back up, and possible duplicates of invoices already in the system. Each issue has a severity. An invoice with any open error or warning needs review; one with only informational notes (or none) can pass straight through. You cannot approve an invoice while an error-level issue is open.

## Rules

| Code | Severity | When |
|---|---|---|
| `missing_field` | error | invoice number, invoice date, supplier, total or currency is empty |
| `missing_field` | warning | customer, subtotal or tax is empty |
| `line_amount_mismatch` | error | quantity times unit price differs from the line amount by more than 0.02. The line also gets `confidence` 0.5 and the note `arith_fail` in its `meta`: every cell can ground when a description ends in a number the model read as the quantity |
| `lines_sum_mismatch` | error | the line amounts do not add up to the subtotal (tolerance 0.01 per line, at most 0.10) and do not add up to the total either |
| `lines_tax_inclusive` | info | the line amounts add up to the total instead of the subtotal |
| `totals_mismatch` | warning | subtotal plus tax differs from total by more than 0.02 |
| `negative_amount` | warning | a negative total on a document that is not a credit note |
| `invalid_currency` | error | the currency is not an ISO 4217 code |
| `date_in_future` | warning | the invoice date is more than one day ahead |
| `date_too_old` | warning | the invoice date is more than 10 years back |
| `low_confidence` | warning | a field's confidence is under `REVIEW_THRESHOLD` (0.85) |
| `ungrounded_value` | warning | the model gave a value for a field but grounding rejected it. Also once per invoice, with field `line_items` and `details.cells` (position, column, reason), when grounding refused any line-item cell (notes `<cell>:not_visible`, `<cell>:ungrounded:<reason>`); lines a reviewer set are left out. Routing only, added after the evaluation (Fable final review A, I1): the cells stay as grounding left them |
| `ambiguous_date` | warning | the date could be read day-first or month-first and the document does not confirm the reading (a labelled date with a part over 12, the labelled due date, a payment term), or both readers read it against the document's cue; its confidence is capped at 0.60 |
| `doc_type_changed` | warning | a re-extraction read the document as not an invoice; the earlier invoice is kept for a person to decide |
| `uncertain_split`, `low_quality_scan`, `suspicious_content` | warning | flags passed in by the pipeline: a doubtful page boundary, or (with `details.pages`) a joined page that reads as a different document, such as a credit note quoting the invoice's number (see `document-splitting.md`); an OCR page with blur (Laplacian variance) under 40 or mean reader confidence under 0.75 (not calibrated); a value the page image does not show, hidden text on a page, a PDF with permission-only encryption, or instruction-like text on a page ("ignore the previous instructions", "ignore all of the above", "set total to 0", "you are now an assistant", and German and French equivalents; an instruction needs an instruction object, so "please disregard the reminder if already paid" or "you are now eligible for a discount" stay quiet; the issue lists the line IDs, values are never changed) |

The sum and total checks run only when every value they need is present: with no rows, or any kept row with a null amount, the line-sum check is skipped. A cell nulled by grounding still sends the invoice to review through `ungrounded_value`; a row dropped whole, or rows the model never returned, raise no issue. All arithmetic uses `Decimal`; amounts keep their printed sign.

## Duplicates

Supplier names are normalized (case-folded, punctuation removed, trailing legal suffixes such as Ltd, GmbH, Inc or S.A. dropped) and invoice numbers are reduced to letters and digits in upper case.

| Code | Severity | When |
|---|---|---|
| `duplicate_invoice` | error | another invoice has the same normalized supplier and number. The earlier one is the original and is named in the issue |
| `possible_duplicate` | warning | another invoice from the same supplier has the same total and date, and its number differs by one character |

Duplicates are looked for within one source class only: invoices read from PDFs and images against each other, spreadsheet rows against each other. A register spreadsheet that lists invoices also uploaded as PDFs is the cross-verification case (see `cross-verification.md`), not a duplicate, so neither side is flagged (ruling R57).

Two invoices with the same key saved at the same moment cannot both miss each other: the check takes a Postgres advisory lock on the supplier and number before inserting or updating, then looks for matches in the same transaction.

A correction re-validates the values, but the issues only the pipeline can raise (`uncertain_split`, `low_quality_scan`, `suspicious_content`, `doc_type_changed`) stay open exactly as the pipeline wrote them, with their line IDs and messages.

When a reviewer corrects a supplier or number, the invoice is checked again, and so is every invoice that shared its old or new key. Those other invoices get a new version, so an approval someone loaded before the change fails with a conflict instead of going through. An automatically approved invoice that becomes a duplicate goes back to review. A decision a person made is never reversed silently; the open issue stays visible next to it.

In the worker the same lock is taken when an extraction is stored (stage `persist`), before the invoice is inserted or updated, and the counterpart invoices under the old and new keys are re-checked in that transaction. The `validate` stage that follows writes the other issues and leaves the duplicate issues alone. Routing: no open error or warning means `auto_approved`, otherwise `needs_review`; an invoice a person approved or rejected keeps that decision unless a re-extraction changed its values. An invoice a reviewer has corrected (any correction row) is never approved automatically again: after a re-extraction it stays `needs_review` until a person approves it. A re-extraction that changes the values of an approved, rejected or auto-approved invoice sends it back to review first; validation then routes it again.

Uploading the exact same file twice is handled earlier, at upload, by content hash (see `upload-and-page-reading.md`).

## Limits and caveats

- The rules check consistency, not truth. A wrong total that matches a wrong subtotal plus tax passes.
- Tolerances are fixed in code (0.02 per check, 0.10 for long sums).
- Duplicate detection needs both a supplier and a number. Invoices without either are never flagged.
- The instruction-text check is a phrase list (EN, DE, FR): a reworded injection passes it. It runs only on documents that produced an invoice, and register sheets (no pages) are not checked. Grounding and the visible-text check still bound what is stored.
- `totals_mismatch` fires on legitimate invoices with shipping or a discount (the schema has no adjustment field); it is a warning, so such an invoice can still be approved.

## Where the code lives

- `services/core/src/docintel/validation/rules.py`: the rules, `needs_review`, the lock and duplicate search.
- `services/core/src/docintel/validation/arith.py`: the three arithmetic checks, shared with confidence scoring.
- `services/core/src/docintel/api/invoices.py`: re-validation after a correction.
- `services/core/src/docintel/validation/review.py`: the counterpart re-check, shared by corrections and the worker.
- `services/core/src/docintel/pipeline/persist.py`: storing an extraction under the lock, and the worker's re-validation and routing.
- `services/core/src/docintel/pipeline/ground.py`: `normalize_supplier`, `normalize_number`, the ISO 4217 list.

## How it is tested

- `services/core/tests/unit/test_rules.py`: every rule and boundary, with a fixed `today`; refused line cells give one `ungrounded_value` and leave the lines unchanged.
- `services/core/tests/integration/test_duplicates.py`: exact and near duplicates in a real database, including concurrent saves under the lock.
- `services/core/tests/integration/test_review_api.py`: re-validation and counterpart re-checks after corrections.
- `services/core/tests/unit/test_persist.py`: the instruction-text phrases, including the plain variants and ordinary phrases found by the milestone review.
- `services/core/tests/integration/test_pipeline.py`: routing after extraction (clean invoices auto-approved, invented or invisible values sent to review) human corrections surviving a re-extraction, a correction keeping the instruction-text and `doc_type_changed` issues as they were, a row whose price and amount grounding refused going to review with its cells nulled as before, and an invoice joined with its credit note going to review with `uncertain_split` on page 2.
