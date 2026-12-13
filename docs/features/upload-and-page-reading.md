# Upload and page reading

Status: built and running end to end. This page covers the first part of the pipeline, from upload to stored pages. Splitting and extraction follow in `document-splitting.md` and `ai-extraction.md`.

## What it does for you

You drop PDFs, images (PNG, JPEG, TIFF, WebP, GIF, BMP), Excel workbooks (XLSX, XLS) or CSV files on the Files screen, or post them to `POST /api/v1/files`. Up to 50 files go in one request and each can be up to 500 MB. Each file then moves through its stages while you watch: uploaded, processing, and finally completed, completed with errors, failed, or rejected with a reason such as `encrypted` or `macro_enabled`.

Uploading the same bytes twice does not create a second file. The response points at the existing one through `duplicate_of`.

For every page of a PDF or image, the system keeps a 300 DPI PNG and the text on it as numbered lines with pixel boxes. That is the raw material for extraction, and it is what the review screen will draw evidence boxes on.

## How it works

1. The API streams each multipart part straight into the blob store, encrypting it with a fresh per-file key and hashing it as it goes. Nothing is buffered whole. The database row is inserted with `ON CONFLICT (sha256)`, which is how duplicates are caught even when two uploads race.
2. A durable workflow starts for the file. If the API dies between storing and enqueueing, the worker finds the file on startup and starts it.
3. Inspect: the worker streams the file to the parser sandbox, which decides its real type from the bytes (never the name), checks the limits and refuses what it cannot read safely.
4. Acquire: pages are rendered in batches of eight, one page per parser request (so the worker never holds more than one page image per batch). A PDF page with a usable text layer keeps it. A page with almost no text, broken characters, hidden text or one big image goes to the OCR service, as does every page of an image file. OCR also turns sideways and upside-down pages upright, and the corrected image replaces the stored page.
5. Text spans are grouped into visual lines: a span joins a line when the horizontally nearest span overlaps it vertically by more than 0.5 of the shorter height and at least 0.5 of the taller height, or contains it; a span taller than 3 times the median height is a line of its own (`pipeline/layout.py`). Rows over 160 characters are truncated, so a far-right column can be cut off. Spaces are inserted in proportion to horizontal gaps, so table columns survive. Lines get IDs `p{page}l{n}`.
6. Each page PNG is stored encrypted under the file's key, and the lines, boxes and quality figures (character counts, OCR mean confidence, blur, rotation applied, the reason OCR was used) go into the `pages` table.

Every attempt at every stage is recorded with its duration and error code, and the file detail screen shows them as a timeline.

## Failure handling

- A bad file is rejected with a reason code and never retried.
- Load problems (parser busy, OCR busy, timeouts, blob store or database briefly down) are retried five times with backoff that survives a worker restart.
- If a batch of pages fails, each missing page is tried alone, so one bad page fails only that page and the file ends `completed_with_errors`.
- Each user may upload `UPLOAD_DAILY_LIMIT` files a day (2000 by default); beyond it the upload is refused with 429 `rate_limited` and nothing is stored.
- If a worker loses track of a file (an enqueue lost, a database outage), its supervision loop catches it within a few minutes: a file left `uploaded` is enqueued, a file stuck `processing` with no workflow becomes `failed` / `interrupted` and can be reprocessed, and a workflow that died on a database error is resumed by a worker restart.
- Files share OCR capacity: each file has at most one batch of 8 pages in the OCR queue at a time, and the queue allows 4 batches at once, so a 2000-page scan cannot starve everyone else.

## Limits and caveats

- Limits: 500 MB per file, 2000 pages per PDF, 100 megapixels per image, 50 files per request. The parser holds the full list (`services/parser/README.md`).
- A PDF that needs a password to open is rejected. One with only a permissions password is accepted and flagged.
- Spreadsheets skip page reading: the worker reads their rows from the parser instead. See `spreadsheets.md`.
- A single file uses at most one of the four OCR slots, so one large scan on an idle system is slower than it could be.
- Reprocessing a file (`POST /files/{id}/reprocess`, reviewer) re-runs its failed documents, or all of them with `only_failed=false`, as a new run; corrections on a re-run document survive (a document replaced by a segment edit or a re-split is deleted with its corrections). Page images are served to the browser by `GET /files/{id}/pages/{n}/image` (viewer). Both are in `services/core/src/docintel/api/files.py` and `erasure.py`.

## Where the code lives

- `services/core/src/docintel/api/files.py`: streaming upload, list, detail.
- `services/core/src/docintel/pipeline/workflows.py` and `stages.py`: the workflows, queues, retries and stage records.
- `services/core/src/docintel/pipeline/layout.py`: spans to lines.
- `services/core/src/docintel/blob.py`: encrypted storage.
- `services/parser/` and `services/ocr/`: the two services the worker calls.
- `web/src/app/files/` and `web/src/components/upload-zone.tsx`, `file-table.tsx`, `stage-timeline.tsx`.

## How it is tested

- `services/core/tests/integration/test_ingest.py` runs uploads and the workflow against the test database and blob store, with fakes and with the real parser and OCR, including duplicates, rejections, failing pages and retries.
- `services/core/tests/unit/test_layout.py` covers line grouping.
- The parser and OCR suites (`make test-parser`, `make test-ocr`) cover the services themselves.
- `web/src/lib/__tests__/upload.test.ts` covers batching and progress in the browser.
