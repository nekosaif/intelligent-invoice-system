# Spreadsheets

Status: built. After inspection the worker reads each sheet's rows from the parser, maps the columns with one LLM call per sheet and turns the rows into invoices.

## What it does for you

Invoice registers and line-item exports arrive as spreadsheets as often as PDFs. The system reads them without letting a language model touch the numbers. A model looks at the header and a short sample once per sheet to decide which column holds what. Code then converts every row. A 100,000-row sheet costs one model call, and no value in it can be invented. Each value's evidence is a cell reference such as `Invoices!C7`, which the review screen shows in place of a page image.

## How it works

1. Inspection (parser). The type comes from the bytes. Workbooks with macros (`xl/vbaProject.bin`) are refused, archives whose declared size is over 1 GB are refused as zip bombs, and a workbook over 2 million cells is refused before any row is converted. CSV encodings are detected (UTF-16 needs a BOM) and the delimiter is sniffed from comma, semicolon, tab and pipe. The parser returns each sheet's name, rows and columns. Formulas are never evaluated and macros are never run; calamine reads the stored values.
2. Mapping (one LLM call per sheet). The model sees up to 20 non-empty leading rows, each cell cut to 60 characters, and returns the sheet kind (`register`, `line_items`, `single_invoice` or `other`), the header row, and a column index for each of twelve fields: the eight header fields plus description, quantity, unit price and amount.
3. Checking the mapping (code). A mapped column survives only if it exists and its header cell is not empty. If two fields of the same kind point at one column (total and amount, or supplier and customer), both are dropped as ambiguous. If the call fails, the sheet is treated as `other` and skipped; the file does not fail, and if no sheet produces an invoice it ends `completed` with zero invoices and no error code.
4. Rows to invoices (code).
   - `register`: one invoice per row.
   - `line_items`: rows grouped by normalized invoice number, in first-seen order. A row with a blank number continues the invoice of the row above and is noted `inherited_invoice_number`. Rows before the first number share one invoice flagged `no_invoice_number`.
   - Empty rows and totals rows ("Total", "Grand total", "Sum", "Subtotal" with no invoice number) are skipped.
   - `single_invoice`: the sheet is rendered as page lines, one line per row, and goes through the normal extractor.
   - `other`: nothing.
5. Values are read with the same parsers as page grounding: amounts from text become `Decimal` (never via float), dates are converted to ISO (an ambiguous day/month keeps the day-first reading with a note, and its confidence is capped at 0.60, under review), currencies are normalized. One rule differs from printed documents: in a sheet a lone `.` is the decimal point, so a CSV string `12.500` is 12.5 and `250.000` is 250, never thousands. The comma is not treated the same way: a cell `1,659` reads as 1659, not 1.659, because a comma with three decimals is taken as a thousands mark (see Known limits in the architecture page). Only a column whose other cells prove a `.` thousands mark (`1.234,56` or `1.234.567`) reads `12.500` as 12500. A cell that cannot be read becomes null with a note.

6. Storing (code, worker step `prepare_documents` on the `llm` queue). Each register or line-item invoice gets its own `documents` row and is stored like any other invoice: source `sheet` on every field, a confidence from the same signals as page values (a cell counts as exact), the duplicate check, validation and indexing. A `single_invoice` sheet is stored as one page and becomes a pending document that goes through the normal extraction stages.

The parser serves rows in windows of at most 5000 rows (fewer for wide sheets: `min(5000, 500000 // columns)`). The worker currently collects a sheet's rows before converting them (at most 2 million cells, the parser's cap).

Reprocessing a spreadsheet maps its sheets again (one call per sheet) and updates the same invoices: each is keyed by its sheet and the first row it came from, so a reviewer's corrections stay. Invoices whose rows no longer map are removed (with their corrections, R36), but only from a sheet that mapped this time: if the mapping call fails or the sheet now reads as `other`, its earlier invoices stay as they were.

## Limits and caveats

- Workbook date cells stored as plain text or serial numbers that do not parse become null with a note.
- A blank invoice number in a register is not inherited from the row above; only `line_items` sheets carry numbers forward.
- The parser caps CSV files at 200 MB and workbooks at 2 million cells.
- Each column-mapping call is recorded in `extraction_runs` on its sheet's first document, so spreadsheet cost reaches the stats. A sheet that produced no invoice charges its call to another document of the file; a file with none at all has no row to carry it.
- Every row-invoice is embedded on its own. A very large register is slow to index on the CPU embedding server; searching by keyword works meanwhile. A row-invoice whose embedding call fails keeps its search text and is embedded later by `python -m docintel.cli reindex`.
- Known limit (I13, not fixed): a sheet is read into memory and converted in one `prepare` step on the `llm` queue, one transaction and one embedding call per row. A transient error late in a 100,000-row register restarts the sheet from row 0, and the step holds an `llm` slot throughout. Chunked, checkpointed conversion is the upgrade if large registers become common.
- A `single_invoice` sheet goes through the page extractor and page grounding, where a lone `.` followed by three digits still reads as thousands.
- Spreadsheets are also the right-hand side of cross-verification (see `cross-verification.md`).

## Where the code lives

- `services/parser/src/parser_svc/sheet.py` and `sniff.py`: safe reading, limits, encodings and delimiters.
- `services/core/src/docintel/pipeline/sheets.py`: `map_sheet`, `validate_mapping`, `rows_to_invoices`, `sheet_as_pages`.
- `services/core/src/docintel/pipeline/document.py`: the worker side (`_sheets`, `sheet_extracted`, `sheet_key`).
- `services/core/src/docintel/ai/prompts/map_columns.v1.md` and `SheetMapping` in `ai/schema.py`.

## How it is tested

- `services/parser/tests/test_sheet.py` and `test_hardening.py`: real XLSX, XLS and CSV files built in the test, encodings, delimiters, macro workbooks, zip bombs and cell limits.
- `services/core/tests/unit/test_sheets.py`: mapping checks, register and line-item conversion, totals rows, inherited numbers, money and dates (a sheet's `12.500` is 12.5 unless its column proves dot grouping), streaming, and a test that a huge sheet costs exactly one model call.
- `services/core/tests/integration/test_pipeline.py`: a three-row register becomes three invoices with one LLM call, cell evidence and sheet confidence, and a reprocess keeps the same three.
