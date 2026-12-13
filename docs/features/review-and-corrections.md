# Review and corrections

Status: the review API and the review screen are built and tested end to end against the database. On a live stack it needs invoices from the pipeline (see `ai-extraction.md`). With the mock API (`pnpm dev:mock` in `web/`) the whole screen can be used today.

## What it does for you

The **review queue** (`/review`, "Review" in the sidebar with the number waiting) lists every invoice that needs a person, oldest first. Filter it by file, supplier, invoice date or problem (for example "Uncertain split"), download the listed rows as CSV, and press Start reviewing. Each file's page also says how many of its invoices wait and links straight into that file's queue.

The review screen puts the page next to the extracted values. Focus starts in the first field with an error or warning, and its evidence is outlined on the page image. Zoom the page (Fit to 300%), show every field's box at once and click one to go to its field, or step to the page before or after the document to check where it starts. Each field shows a confidence band with the percentage and why ("Close but not exact match to the page text. Second read disagreed."), and "Read as" when the page said something different from the stored value. Issues are written as sentences from the API's codes and numbers ("Line 4: 1 × 420.00 is 420.00, but the amount reads 240.00."), each with a jump to its field or line; a duplicate opens side by side with the earlier invoice. When a doubtful value is right, "Correct as read" (Alt+Y in the field) records that and clears the doubt.

Approving with an open error takes you to the error instead; approving over open warnings asks once and lists them. Reject asks why (not an invoice, duplicate, unreadable, wrong page range, other). From the queue each decision moves on to the next invoice. Approved invoices are locked until you choose Edit, because saving a change sends them back to review. The history drawer shows decisions with their reasons, corrections (a confirmation reads "Confirmed as read") and every extraction run.

A document the model declined to read becomes an empty invoice: open it from the file's documents (or View pages first) and type the values from the page.

Keyboard: Enter saves all changed fields; Escape reverts the field in focus and a second Escape leaves it; Ctrl+Enter (Cmd+Enter) saves, approves and goes to the next invoice; Alt+Y confirms a field as read. Single keys, which "Keyboard shortcuts" in the sidebar turns off: A approves, R rejects, E edits, `.` and `,` next and previous issue, N and P next and previous invoice in the queue, `[` and `]` page, `+` `-` `0` zoom, H history, `/` search.

## How it works

`GET /api/v1/invoices` lists invoices with filters (file, needs review, review status, supplier, date range, and `issue_code` for invoices with an open issue of that code), issue counts and each invoice's `version`. With `needs_review=true` or `sort=queue` the order is the review queue's: invoices that need review first, then oldest first, so a reviewer works the backlog from the top and can approve straight from the list with the listed version. With `file_id` the invoices come in document order (first page, then ID); otherwise newest first. `GET /api/v1/invoices/{id}` returns the fields, each field's metadata (confidence, evidence boxes, the rejected candidate if grounding refused one, notes, source), line items, issues, the pages, the document's page range and the current `version`. Money is sent as decimal strings.

`PATCH /api/v1/invoices/{id}` (reviewer) corrects values:

- Values are strings. `null` clears a field, and so does an empty string for a text field.
- `line_items`, when present, replaces the whole list, matched by position. Lines left out are deleted, and the deletion is recorded as a correction. A new line with every value empty is refused with 422.
- Each changed value writes one row to `corrections` with the old value, the new value and the user. The field is marked `source: "human"` with confidence 1.0; its evidence is kept.
- Editing line items (changing, adding or deleting a line) marks the list as the reviewer's (a server-side marker, not returned in `field_meta`, which carries only the eight fields): a later re-extraction keeps the stored list as it is, deletions included.
- `confirm: ["total", ...]` says a value is right as read: the field keeps its value, becomes `source: "human"` with confidence 1.0, gets a correction row whose old and new values are equal, and its `low_confidence`, `ungrounded_value` and `ambiguous_date` issues go away. A confirmation alone never changes the review status, so confirming a field on an approved or rejected invoice keeps the decision; a changed value sends the invoice back to `needs_review`. Only the header fields can be confirmed (line items raise no confidence issues); any other path is 422 `invalid_value` with detail `confirm`. A field already set by a person, or changed in the same request, gets no extra row. Confirmations are not counted as corrections in `/stats` or `/metrics`.
- In the same transaction, the invoice is re-validated and duplicates are checked again, for this invoice and for any invoice that shared its old or new supplier and number. Any applied correction sends the invoice back to `needs_review`. The search index is updated after the commit.

`POST /api/v1/invoices/{id}/approve` and `/reject` (reviewer) record the decision. Approve fails with 409 `open_errors` while an error-level issue is open. Both take an optional body `{"reason": "..."}` of at most 500 characters. The reason is free text, so it is not written to the audit log (IDs only); it is stored as a `corrections` row with the reserved path `review_reason` in the same transaction, which erasure removes with the invoice.

`GET /api/v1/invoices/{id}/history` returns `corrections` (field changes and confirmations), `runs` (extraction runs) and `decisions`: every approve, reject and correction from the audit log, newest first, with the user's email and the reason when one was given.

Each issue's `details` carries the numbers a sentence needs, and `message` stays a developer string: `{expected, actual}` (plus `quantity`, `unit_price`, `position` for a line, `subtotal`, `tax` for totals) for arithmetic, `{confidence, threshold}` for `low_confidence`, `{reason}` for `ungrounded_value`, `{actual, today}` or `{actual, cutoff}` for dates, `{original_invoice_id}` or `{other_invoice_id}` for duplicates. Money is a decimal string. A line issue's `field` is `line_items[<position>].amount`, with the stored position.

`GET /api/v1/files/{id}/pages/{n}/image` (viewer) returns the stored page as PNG, decrypted with the file's own key on the server. It is sent with `Cache-Control: private, no-store`, so the browser keeps no copy; 404 when the page, its image or the file does not exist (an erased file has none). Evidence boxes are in this image's pixels.

## Concurrent edits

Every write (PATCH, approve, reject) must send `If-Match: <version>`. Without it the API answers 428; with a stale version, 409 `version_conflict`. The update itself is a compare-and-swap on `version`, so two reviewers saving at once cannot overwrite each other, and an approval cannot go through on values that changed after the page was loaded. The screen then tells you which of your changes were not saved, with their values, and shows the current data.

## Audit

The audit log records invoice views (at most once per user and invoice every 10 minutes), corrections, approvals and rejections, with the user, the invoice ID and the client address. It holds IDs and action names only. The app's database role cannot update or delete audit rows or corrections.

## Limits and caveats

- The review threshold (`REVIEW_THRESHOLD`, 0.85) applies to the whole system, not per field or per supplier.
- Re-extraction (Rerun all, Reprocess failed) keeps every field a person corrected (`pipeline/persist.py`); an approval or rejection stays unless the new reading changes a value, and then the invoice goes back to review. Changing a document's page range is different: that document is deleted with its invoice, corrections and decision included, and read again; the Fix page ranges dialog lists those documents and asks for a tick when one was reviewed.

## Where the code lives

- `services/core/src/docintel/api/invoices.py`: list, detail, history, PATCH, approve, reject.
- `services/core/src/docintel/api/erasure.py`: the page image route.
- `services/core/src/docintel/validation/rules.py`: what is re-checked after a correction.
- `web/src/components/review-screen.tsx`, `field-form.tsx`, `line-items.tsx`, `page-viewer.tsx`, `issue-list.tsx`, `history-drawer.tsx`, `reject-dialog.tsx`, `compare-dialog.tsx`; `web/src/app/review/page.tsx` for the queue; `web/src/lib/issues.ts` for the issue and note sentences; `web/src/lib/shortcuts.ts` for the shortcut switch; `web/src/lib/unsaved.ts` for the leave-page guard.

## How it is tested

- `services/core/tests/integration/test_review_api.py`: corrections and their records, confirmations, decisions with reasons, the review-queue order, `issue_code` and `version` in the list, line issue paths and details, line-item replacement, clearing values, re-validation, counterpart duplicate re-checks, `If-Match` handling and conflicts, approve with open errors, roles, audit rows; `test_page_image_is_private` for the page image (content, headers, 401, 404).
- `services/core/tests/unit/test_review_pure.py`: value parsing and the wire format for money.
- `web/src/components/__tests__/review-screen.test.tsx` and `field-form.test.tsx`: saves, conflicts, shortcuts and the unsaved-changes guard, against mock responses; `web/src/lib/__tests__/issues.test.ts`: the sentences written from the API's developer strings and details.
- `web/e2e/mock/review.spec.ts` and `workflow.spec.ts` (Playwright, mock API): the queue and decide-and-next, the keyboard loop, correct as read, locking, reject reasons, zoom, the refused document's empty invoice, duplicates.
