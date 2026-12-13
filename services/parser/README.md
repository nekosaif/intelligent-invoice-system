# parser: the sandbox for untrusted files

Every uploaded byte is parsed here and nowhere else. The service decides what a file really is, enforces the size limits, renders PDF and image pages to PNG with their text layer, and reads spreadsheets into rows.

## Why it is a separate service

PDF, image and spreadsheet parsers are large native code bases (pdfium, Pillow, calamine) and the files come from outside. If a hostile file crashes or takes over a parser, it should land in a place that holds nothing worth stealing and can reach nothing. So the container has:

- no secrets, no `env_file` and no volumes;
- one network, `sandbox`, which is internal and shared only with the worker;
- a read-only root filesystem, a non-root user (uid 10001), all capabilities dropped and `no-new-privileges`;
- a 9 GB memory limit with no swap and a cap of 256 processes;
- a 2 GB `/tmp` tmpfs mounted `noexec,nosuid`, which holds the blob cache and per-request scratch space.

Inside the container, the HTTP server never touches file contents. Every parse runs in a short-lived child process (`run_child` in `app.py`) that caps its own memory (`RLIMIT_AS`, 1.5 GB) and output file size (`RLIMIT_FSIZE`, 64 MB) before it opens anything. The parent kills the child at its deadline and maps how it ended to an HTTP status. A segfault in pdfium costs one child, not the server.

The server runs under gunicorn with 2 workers. Each worker allows 2 children at a time and waits up to 10 seconds for a free slot before answering 503 `busy`.

## Endpoints

| Method and path | Does |
|---|---|
| `POST /blobs` | Streams a file into the cache (body = raw bytes, `Content-Length` required, optional `X-Declared-Name` for the extension). Returns `{sha256, size, kind, pages, sheets, sheets_meta, flags}` |
| `POST /pdf/{sha256}/pages?start&end&dpi` | Renders pages `start..end` (1-based, inclusive, at most 8, DPI 72 to 400, default 300) |
| `POST /image/{sha256}/pages?start&end` | The same for image files. Only TIFF has more than one page |
| `GET /sheet/{sha256}` | Sheet names and sizes |
| `POST /sheet/{sha256}/rows?sheet&start&end` | Rows `start..end` of one sheet (0-based, end exclusive) as JSON |
| `GET /blobs/{sha256}` | 200 if the file is cached, 404 if not |
| `GET /healthz` | `{"status": "ok"}` |

`kind` is one of `pdf`, `image`, `xlsx`, `xls`, `csv`, decided from the bytes with libmagic and a structural check. The file name and MIME type sent by the client are never used for this. When the declared extension disagrees with the detected kind, `flags` includes `extension_mismatch`. A PDF protected by an owner (permissions) password opens without one and is accepted with the flag `permissions_encrypted`.

Each rendered page comes back as a PNG (base64) plus its text spans with pixel boxes, and these figures: `char_count`, `bad_char_ratio`, `hidden_text`, `image_coverage`, `truncated_spans`, and `needs_ocr` with a `reason`. A PDF page needs OCR when it has fewer than 20 characters (`no_text`), more than 5% unreadable characters (`bad_chars`), hidden text (`hidden_text`), or is over 85% image with fewer than 200 characters (`image_page`).

Pages are rendered at most 3500 px on the long side. Small images are scaled up by the smallest whole factor that reaches 1000 px, and EXIF orientation is applied.

## Error semantics

Every error body is `{"reason": ...}`. Callers act on the status code.

| Status | Meaning | Reasons |
|---|---|---|
| 422 | The file itself is bad. Retrying will not help | `unsupported_type`, `corrupt`, `encrypted`, `macro_enabled`, `zip_bomb`, `pixel_bomb`, `too_large`, `too_many_pages`, `empty`, `bad_range` |
| 404 | `not_found`: the file is not in the cache, or was evicted during the request. Post it again and retry | |
| 503 | Load, not the file. Retry with backoff | `busy` (cache or scratch full, no child slot, the child was killed by the OOM killer, or its output was unusable), `timeout` (the parent's deadline) |
| 500 | `error`: a bug in this service | |

A child that raises, crashes with SIGSEGV, SIGBUS, SIGILL, SIGFPE, SIGABRT or SIGTRAP, or hits its own memory or file-size cap is treated as a bad file (422). A rows request that hits those caps returns `bad_range` with `max_rows`, because a smaller window will work.

## Limits

| Variable | Default | Limit |
|---|---|---|
| `MAX_FILE_MB` | 500 | Upload size |
| `MAX_PDF_PAGES` | 2000 | Pages per PDF, frames per TIFF |
| `MAX_IMAGE_MP` | 100 | Pixels per image or frame, in megapixels |
| `MAX_WORKBOOK_MB` | 1024 | Declared uncompressed size of an XLSX archive |
| `MAX_WORKBOOK_CELLS` | 2,000,000 | Cells in a workbook, checked before rows are converted |
| `MAX_CSV_MB` | 200 | CSV size |
| `PARSE_TIMEOUT_S` | 120 | Inspection (`POST /blobs`, `GET /sheet`) deadline |
| `PAGE_TIMEOUT_S` | 60 | Deadline for one pages request |
| `SHEET_TIMEOUT_S` | 60 | Deadline for one rows request |
| `CACHE_MB` | 1024 | Cached files kept; least recently used are evicted |
| `TMPFS_MB` | 1536 | Budget for cache, in-flight uploads and scratch inside the 2 GB tmpfs |
| `CHILD_MEM_MB` | 1536 | `RLIMIT_AS` of each child |
| `CHILD_FSIZE_MB` | 64 | `RLIMIT_FSIZE` of each child (page PNG, rows JSON) |

Rows per request are capped at `min(5000, 500000 / columns)`. Uploads reserve their declared size in the cache before the first byte arrives, so concurrent uploads cannot overbook the tmpfs.

## Hidden text

A PDF can carry text a person never sees: white on white, zero-size fonts, text under an image, text outside the page, glyphs squeezed together, invisible render modes. An LLM reading the text layer would see it. The parser drops such text objects and marks the page `hidden_text`, which sends it to OCR so the model reads only what is printed. It checks the geometry of each text object and compares two low-resolution renders of the page, with and without text, to see whether the text leaves visible ink.

This is a best-effort filter. Known gaps: hidden text under visible decoy text in the same spot, patterned covers, partly clipped or partly overlapped text, and fonts whose glyph shapes disagree with their Unicode mapping. The guarantee that no stored value comes from invisible text belongs downstream, in the core's grounding stage, which re-reads cited text-layer lines with OCR and nulls values the two readings disagree on.

The re-check is `pipeline/visible.py` in the core, run in the `ground` stage.

## Known limits

- A file that reliably crashes or exhausts a child in a way that looks like load (for example, the OOM killer) gets 503, so the core retries it and records `parser_overloaded`.
- A rows response over 64 MB returns 503 `busy`. The caller must ask for fewer rows.
- Scratch space for page renders is counted but not reserved, so a render can still hit a full tmpfs under heavy load and return 503.

## Tests

```bash
make test-parser
# or
cd services/parser && PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -v
```

The tests build hostile inputs on the fly (zip bombs, pixel bombs, macro workbooks, encrypted and hidden-text PDFs, hanging and crashing children) and run the app in-process. No Docker is needed.
