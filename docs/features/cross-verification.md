# Cross-verification

Status: built and tested end to end against the database: the matching logic, the API routes that load two files' invoices, run the match and store the result, and the web screen. On a live stack it needs files the pipeline has turned into invoices (see `ai-extraction.md`).

## What it does for you

Pick two files, for example a folder of supplier PDFs and the accounting register exported to Excel, and the system lines up their invoices and reports, for each pair, whether they agree:

| Outcome | Meaning |
|---|---|
| `match` | Paired, and every compared value agrees |
| `mismatch` | Paired, with the differing values side by side |
| `missing_right` | In the left file only |
| `missing_left` | In the right file only |

Compared values: total, subtotal and tax (within 0.01), invoice date, currency, the number of line items and the sum of line amounts. A value missing on either side is not reported as a difference.

## How it works

Pairing runs in two passes and is deterministic.

1. Equal invoice numbers, after normalization (letters and digits only, upper case). If a number appears more than once on one side, the first occurrence pairs and the extras are reported as missing with the note `duplicate_on_side`, so nothing disappears.
2. For what is left, a similarity score: `0.5 x supplier name similarity + 0.3 if the totals are equal + 0.2 if the dates are equal`, with supplier names normalized as for duplicate detection. Pairs are taken greedily from the highest score down while the score is at least 0.8. Ties break by position in each file.

A score of 0.8 is only reachable when the totals are exactly equal, so candidates are generated per total, and within a total only between invoices that share a date or a supplier. A unit test pairs two sets of 10,000 invoices and requires it to finish in under 5 seconds.

The output lists left-file invoices in their order, then the unpaired right-file invoices. Money in the differences uses the API's money format: two decimals unless the stored value has more (`"250.00"`, `"12.3456"`).

## The API

- `POST /api/v1/reconciliations` (reviewer), body `{left_file_id, right_file_id}`. Both files must have finished processing (`completed` or `completed_with_errors`); otherwise 409 `not_completed`, and 404 if either file does not exist. Each file's invoices are loaded in page order, with each invoice's line amounts, then matched. The result is stored as a snapshot and returned with status 201: `{id, left_file_id, right_file_id, created_at, summary: {match, mismatch, missing_left, missing_right}, items: [{left_id, right_id, outcome, diffs: {field: [left, right]}, notes}]}`.
- `GET /api/v1/reconciliations/{id}` (viewer) returns the same snapshot.
- `GET /api/v1/reconciliations?limit=&offset=` (viewer) lists snapshots newest first, with their summaries but without items.

A snapshot does not change when an invoice is corrected later; run a new reconciliation to see the effect. Erasing either file deletes every reconciliation that names it.

## Limits and caveats

- Invoices without a number and without a total are never paired.
- Totals must be exactly equal for the second pass; 10.00 and 10.01 stay unpaired (and then show as two missing items rather than one mismatch).
- Invoices with an empty supplier never pair in the second pass.
- If thousands of invoices share one total and one date, the second pass slows towards quadratic within that group.
- A line item without an amount counts towards the line count but adds nothing to the line sum.
- Reconciling a file with itself is refused with 422 `invalid_request`.

## Where the code lives

- `services/core/src/docintel/reconcile/match.py`: `reconcile(left, right)`.
- `services/core/src/docintel/api/reconcile.py`: the routes, loading invoices and storing snapshots.
- `services/core/src/docintel/db/models.py`: `reconciliations` and `reconciliation_items`.
- `web/src/app/reconcile/`: file pickers, outcome counts and the difference table.
- `eval/run.py --dataset register`: scores this against the synthetic register with injected mismatches.

## How it is tested

- `services/core/tests/unit/test_reconcile.py`: number pairing, duplicates on one side, fuzzy pairing and ties, the kinds of difference, the money format, and the 10,000 x 10,000 timing case.
- `services/core/tests/integration/test_review_api.py` (`test_reconciliation_*`): the snapshot, summary and list order, roles, and the 409 for unfinished files.
- `web/src/app/reconcile/__tests__/reconcile.test.tsx`: the screen against mock data.
