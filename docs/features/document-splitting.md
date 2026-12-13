# Document splitting

Status: built. After page acquisition the worker splits every PDF or image file and creates one `documents` row per invoice; each document is then extracted on its own.

## What it does for you

A scanned batch often arrives as one long PDF holding many invoices. Splitting finds where one invoice ends and the next begins, so each gets its own extraction and its own review. Every boundary records how it was decided and how sure the system is. A document next to a doubtful boundary is marked "uncertain split", and the file screen offers a dialog to fix the page ranges by hand.

## How it works

The splitter looks at each pair of adjacent pages and applies these rules in order:

1. Page counters. If the second page says "Page 1 of N", it starts a new document. If both pages carry counters with the same N and the second continues the first ("2 of 3" after "1 of 3"), they belong together. Confidence 0.98.
2. Invoice numbers. If each page shows exactly one invoice number after a label such as "Invoice No", different numbers split and equal numbers join. A page with several numbers (a statement) does not decide. Confidence 0.95.
3. Otherwise one LLM call sees the last 40 lines of the first page and the first 40 lines of the second and answers whether the second continues the first. These calls run in parallel, up to `LLM_CONCURRENCY` at a time. The prompt names a repeated item-table header, a "continued" or carried-forward line as the strongest signs of a continuation, even when the letterhead or title repeats.

A join the page itself backs is certain (confidence 0.95, note `repeated_table_header: ...` or `continued_marker: ...`). The second page must print no labelled invoice number of its own (labels include "Invoice No", "Invoice:", "Rechnungs-Nr.", "Beleg-Nr.", "N° de facture") and either open (first or second line) with the first page's item-table header, or carry an explicit marker ("continued on", "(continued)", "carried/brought forward", "Übertrag", "Fortsetzung", "(suite)", "à reporter"; a bare "continued", as in "thank you for your continued business", is not one). A table header is a digit-free line followed by an item row with an amount, never in the first page's top block (a letterhead above an address is not one), and the first page's item rows must run to its last lines: its table is cut by the page break, not closed by a total. The cue only ever raises the confidence of the LLM's join: the LLM's split verdict always stands, and every other verdict has confidence 0.75 (flagged). On the synthetic dev split's 45 multi-page invoices (dev model, read-only probe) over-splits went from 8 (old grouping, rendering and prompt) to 2 (0027, 0119: LLM split verdicts, which stand) and `uncertain_split` from 45 to 6 documents. The cue fires on 59 of the 63 continuation page pairs and on none of 41 same-template pairs of two different invoices, nor on any of the 204 first pages paired with itself.

Blank pages are separators. They end the document before them, are listed as skipped pages, and the boundary they create has confidence 0.7. The exception is a blank page inside a counted document ("2 of 3", blank, "3 of 3"), which stays inside it.

Any boundary under 0.8 marks the documents on both sides as `uncertain_split`. If the LLM call fails (refusal, invalid output, context overflow), the pages are joined with confidence 0.5, because a page without a header usually continues the one before.

After extraction, a joined document is checked once more (stage `validate`, routing only): if a page after its first opens (first 10 lines) with a different document's title (credit note or memo, debit note, Gutschrift, Storno, Rechnungskorrektur, avoir, facture d'avoir, reminder, Mahnung, Zahlungserinnerung, rappel, relance, statement, Kontoauszug, relevé de compte, at the start of a line) or with a line that refers to an invoice by number ("Re: Invoice No:", "Reference:", "zu Rechnung Nr.", also at the start of a line, so "Seite 2 zu Rechnung Nr." is no reference), and the first page's head does not, the invoice gets an `uncertain_split` issue with `details.pages` and goes to review. This catches an invoice followed by its credit note or reminder, which the number rule joins because both pages show the same labelled number (Fable final review A, C1). The boundary, its confidence, the document's `uncertain_split` column and every value stay as they were; the reviewer fixes the split. Added after the evaluation: on the text layer of the published runs' multi-page documents (30 synthetic test invoices, the 29 test streams, the 1000-page file) it fires on none.

## Limits and caveats

- A file where every page is blank yields no documents.
- The number rule needs a label in front of the number. Numbers printed without one fall through to the LLM.
- An invoice joined with a later credit note, reminder or statement is only flagged, not split: until a reviewer fixes the ranges, the stored values can be the later document's. A reminder printed before its invoice, a title past a page's first 10 lines, or a title that shares its line with the letterhead is not caught.
- The LLM sees only 80 lines per pair, so two invoices from the same supplier with similar headers can be joined by mistake. The confidence and the uncertain flag are there so a person checks those.
- A last page holding only totals and terms (no table header) has no cue, so its join stays flagged; so does a continuation page that repeats the letterhead above the table.
- The LLM pair calls are recorded as one `extraction_runs` row (stage `segment`, with their token usage) on the file's first document.
- Fixing page ranges by hand: `PUT /files/{id}/segments` with `{"segments": [[1, 2], [3, 3]]}`. The ranges must be in order, must not overlap, and must cover every page except blank ones (422 `invalid_segments` otherwise). Documents whose range is unchanged stay as they are, with their invoices and corrections; the others are replaced and extracted again. A replaced document's invoice is deleted with its correction history (as on erasure, R36), and invoices that were its duplicates are checked again. 409 `busy` while the file is processing.
- The worker splits a file once. A reprocess runs the documents again but keeps their boundaries, unless a page acquired by that reprocess belongs to no document; then the file is split again and every document whose range did not change is kept.

## Where the code lives

- `services/core/src/docintel/pipeline/segment.py`: the rules and the LLM fallback.
- `services/core/src/docintel/pipeline/document.py`: `prepare` (runs the splitter as workflow `prepare_documents` on the `llm` queue), `apply_segments` and `check_segments` (shared with the API route).
- `services/core/src/docintel/api/files.py`: `PUT /files/{id}/segments`.
- `services/core/src/docintel/ai/prompts/segment.v2.md` and `PairVerdict` in `ai/schema.py`: the prompt and answer format.
- `services/core/src/docintel/db/models.py`: `documents` with `page_from`, `page_to`, `boundaries` and `uncertain_split`.
- `web/src/components/segments-dialog.tsx` and `web/src/lib/segments.ts`: the manual fix.

## How it is tested

`services/core/tests/unit/test_segment.py` covers each rule, blank pages inside and between documents, statements with several numbers, LLM failures, the uncertain flag, the continuation cues (a cued join is certain, a split or an unbacked join is not, a page with its own number or its table below a header block gets no cue) and the other-document check (Fable's invoice-then-credit-note probe is joined as before and its page 2 named; a repeated header, a continuation header that names its own invoice, body words and a multi-page credit note are not), using a scripted fake LLM. `services/core/tests/integration/test_pipeline.py` splits a 4-page, 3-invoice stream end to end, edits the ranges (bad ranges are 422, a busy file 409, unchanged documents are not re-run) and completes an all-blank file with no documents. The evaluation harness measures boundary F1 on the synthetic multi-invoice streams (`eval/README.md`); the pipeline is wired and the held-out streams set is built.
