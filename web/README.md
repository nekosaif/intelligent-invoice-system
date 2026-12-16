# web: the review app

A Next.js 16 app (App Router, React 19, TypeScript strict, Tailwind 4, TanStack Query). It is where people upload files, watch them move through the pipeline, check extracted values against the page, and search. In the stack it runs as the `web` container behind Caddy, which serves the app and the API from one origin, `https://localhost:8443`. The browser only ever calls `/api/v1/...` on that origin, with the session cookie.

## Screens

| Route | What it shows |
|---|---|
| `/login` | Email and password. After a 401 anywhere else the app comes back here with `?next=` set to the page you were on |
| `/files` | Drag-and-drop upload (batches of up to 50 files, per-file progress, files over 500 MB refused before sending), the file list with status filters and a name filter that looks through every file, each file's invoice counts ("4 invoices, 3 to review, 1 document failed") with a link into the review queue, time left while pages are read (on the file page, then documents extracted with time left), and Reprocess on failed files |
| `/files/[id]` | One file: status, a stage timeline per run (attempts, durations, error codes), each document with its invoice (number, supplier, total, review state, issue counts), View pages for any document, "Review the N that need it", Rerun all (after a dialog that says what it costs and what happens to reviewed work), and Fix page ranges: a filmstrip of the file's pages where a click between two pages adds or removes a document boundary, uncertain splits are marked and stepped through, and the text box remains as "Edit as text" |
| `/review` | The review queue: every invoice awaiting a decision (`review_status=needs_review&sort=queue`: open problems first, then oldest), filtered by file, supplier, invoice date and problem, with issue counts, Download CSV of the listed rows and Start reviewing. A decided invoice leaves it; an approved invoice that an edit sends back to review returns. The nav count and the Operations backlog count the same thing |
| `/invoices/[id]` | The review screen: the stored page image (zoom Fit to 300%, Show all fields, the page before and after the document for context) with evidence boxes over the focused field, the eight fields with a confidence band and its reasons, issue sentences written from the API's codes and details, "Correct as read", line items, Reject with a reason, Approve (errors first, open warnings acknowledged), and the history drawer with decisions, corrections and extraction runs. Approved invoices are locked until Edit. Opened from the queue it shows "2 of 3" and moves on after each decision. A document the model refused opens as an empty invoice to fill in. Spreadsheet invoices show source cells instead of an image |
| `/search` | One box with four modes (Hybrid, Keyword, Meaning, Smart) and filter chips for supplier, date range, total range, currency and review status. In smart mode the sentence is turned into chips you can see, change and remove. Before a search it offers the invoices that need review and an example per mode; results show issue counts and can be downloaded as CSV |
| `/reconcile` | Pick two finished files (type to filter) and compare their invoices: matches, mismatches with the differing values side by side and the money gap, and invoices missing on either side, a page at a time |
| `/operations` | Key figures (waiting for review with the oldest, straight-through and review rates, documents, cost per document and in all), then documents by status, why documents failed, corrections per field as a share of invoices, and stage latency (p50 and p95) |

Role matters in the UI as it does in the API: viewers see no upload, edit, approve or reject controls. Below 1024 px wide the sidebar becomes a top bar with a Menu; from 1024 to 1280 it is a rail of icons, so the review screen keeps its width for the page image.

On the review screen, focus starts in the first field with an error or warning. Enter saves every changed field; Escape reverts the field in focus, and a second Escape leaves it so single keys work again. Ctrl+Enter (Cmd+Enter) saves, approves and, in the queue, moves to the next invoice; Alt+Y confirms the focused field as read. Single keys: A approves, R rejects, E edits a locked invoice, `.` and `,` go to the next and previous issue, N and P move through the queue, `[` and `]` turn pages, `+`, `-` and `0` zoom, H opens the history, `/` goes to search from any screen. They never fire while you type or while a dialog is open, and "Keyboard shortcuts" in the sidebar turns them off (WCAG 2.1.4); the choice is remembered. Every save and decision sends `If-Match` with the invoice version. If someone else changed the invoice first, the app shows what was not saved, with the values, and reloads the current ones. Leaving the page with unsaved edits asks first, for in-app links, browser back and forward, and closing the tab.

Every screen has its API route in the core: login, upload, the file list and file detail (reprocess, page ranges and page images included), the invoice review screen (data, corrections, approve and reject, history), search, reconciliation and operations. The worker turns uploads into invoices, so on a running stack the invoice screens show real data once a file has finished. Only `pnpm dev:mock` answers from fixtures.

## Running it

You need Node 24 or later and pnpm (the version is pinned in `package.json` under `packageManager`).

```bash
cd web
pnpm install
pnpm dev:mock        # http://localhost:3000 with a mock API in the browser
```

`dev:mock` writes `public/mockServiceWorker.js` (git-ignored) and starts Next with `NEXT_PUBLIC_MOCK_API=1`. Mock Service Worker then answers every `/api/v1` call in the browser from fixtures in `src/mocks/`: files in every status, invoices with evidence, issues and history, search, reconciliation and stats. Any password logs you in except `wrong`. The mock keeps the real API's rules (`If-Match`, 409 on a stale version, 428 without the header) so the conflict paths can be tried by hand.

`pnpm dev` without the mock has no proxy to the API. To use the real API, run the whole stack (`make up` at the repository root) and open `https://localhost:8443`. The production image (`Dockerfile`) builds Next's standalone output with the mock switched off and the worker script deleted, and runs as the `node` user.

### Serving under a sub-path

Set `NEXT_PUBLIC_BASE_PATH` (for example `/intelligent-invoice-system`) at build time: `next.config.ts` makes it Next's `basePath`, and the Dockerfile takes it as a build argument (`compose.public.yaml` passes it). Next prefixes pages, `_next/static`, `Link`, `router.push`, `redirect()` and the proxy's CSP matcher by itself. URLs the app builds by hand use `BASE_PATH` and `apiUrl()` from `src/lib/api.ts`: every API call, upload and page image, the sign-in redirect and its `?next=` (which must stay inside the base path), and sign-out. The reverse proxy must forward the prefixed paths unchanged to Next and strip the prefix before `/api/v1`. Unset, the app serves at the root as before. `pnpm e2e:basepath` runs the mock server built with `/intelligent-invoice-system` and `e2e/basepath/` (sign in, the file list, no request outside the base path); run it on its own, since Next allows one dev server per folder.

## Checks

```bash
pnpm test        # vitest + Testing Library, jsdom
pnpm typecheck   # tsc --noEmit
pnpm lint        # eslint
pnpm build
```

`make test-web` at the root runs all four after `pnpm install --frozen-lockfile`. Tests sit next to the code in `__tests__/` folders and cover the API client, upload batching and progress, money formatting, evidence box scaling, the review screen (saves, conflicts, shortcuts, the unsaved-changes guard), the file table, the stage timeline, search chips, reconciliation and operations.

## Testing

Unit tests are under Checks. End-to-end tests use Playwright, Chromium only, from `e2e/`, in two projects.

```bash
pnpm exec playwright install chromium   # once, about 300 MB under ~/.cache/ms-playwright
pnpm e2e                                # mock project (make e2e)
pnpm e2e:stack                          # stack project (make e2e-stack)
pnpm e2e -g "conflict"                  # one test by name; add --headed or --ui to watch
```

**mock** (`e2e/mock/`) needs no backend. It starts `next dev` with the mock API on port 3210 (`E2E_MOCK_PORT`). It reuses a server already on that port only with `E2E_REUSE_SERVER=1` (for example your own `pnpm dev:mock`, since Next allows one dev server per folder), so a different server is never tested by mistake. One spec per screen, using role and label locators:

| Spec | What it checks |
|---|---|
| `auth` | Sign-in goes to `?next`, an off-site `next` is ignored, the wrong-password message, sign-out, and a protected page without a session goes to sign-in and back |
| `upload` | Dropping three files shows a progress bar for each, then Accepted, and each reaches Completed in the list. An unsupported type is refused before sending. The server's sniffing rejection, 413 and 429 each give their message |
| `files` | List: statuses, page counts, live progress, invoice counts with the queue link, the status filter, j/k, and Reprocess only on failed rows. Detail: stage states and attempts, documents with their invoices and notes, "Review the N that need it", the run log, actions shown only when they apply, and the spreadsheet variant |
| `review` | Fields, confidence reasons and issue sentences (never the API's developer string). Evidence boxes, focus on open, the page turn and the page outside the document. Enter saves with `If-Match`, then the next save carries the new version. 409 conflict shows the lost value and reloads. Approve with an open error goes to the error; Reject asks why and the decision shows in History. Locked approved invoices, keyboard (Esc leaves a field, `[` `]` H R, nothing fires while typing), spreadsheet cells, and the viewer role |
| `unsaved` | A nav link, sign out, browser Back and closing the tab each ask when a draft exists and do not ask when none does; the skip link and Back to the same page do not ask; sign out accepted asks once |
| `search` | Keyword, meaning, hybrid and smart modes. Smart chips can be edited and removed. The rate-limited note, filters-only hits, and pagination |
| `reconcile` | Pick two files: outcome counts, the value differences side by side, the filter by outcome, and a refused same-file pair. A viewer sees the read-only sentence and no upload or reprocess |
| `operations` | Every stats table. Money strings are shown exactly as sent (`US$0.004210`), and empty or null figures get their wording |
| `a11y` | An axe scan of every screen, plus the drawer, results and comparison states, with zero serious or critical violations |
| `security` | A file name and a supplier name of `<img src=x onerror=alert(1)>` show as text in the list, detail, review and search, and no dialog fires |
| `workflow` | The review queue and reject-and-next, three decisions in a row draining a file's queue, an edited approved invoice returning to it, search hits without summary fields (older servers), every screen's title after a reload, a filmstrip thumbnail opening its page large, the keyboard loop (Ctrl+Enter save, approve with warnings acknowledged, next; `.` and `,`), the shortcuts switch, correct as read (button and Alt+Y), the phone layout at 390 px with no sideways scroll and the Menu, zoom, show all fields, the filmstrip and its reviewed-work tick, CSV downloads, the refused document's empty invoice and View pages, Rerun all's dialog, duplicate compare, the name filter and finished-file notice, quick search |

The mock API runs in the page, so its state resets on every full page load. Tests that need other answers (a 401, a viewer, 413 or 429, an empty stats response) swap handlers through `window.__mock`, which `src/mocks/browser.ts` exposes in mock mode only. `e2e/mock/helpers.ts` wraps it.

**stack** (`e2e/stack/`) is a smoke test against the running stack through Caddy. `BASE_URL` defaults to `https://localhost:8443`, and the local CA's certificate is accepted. A setup step creates the reviewer `E2E_EMAIL` (default `e2e-reviewer@docintel.test`) with `python -m docintel.cli create-user` in the api container. The password comes from `E2E_PASSWORD`, or a random one is generated on the first run and kept in `e2e/.auth/` (git-ignored). The CLI cannot reset a password, so if that file is lost, set a new `E2E_EMAIL`. The specs check that pages carry a fresh nonce CSP and that the app runs under it. They sign in, upload `data/synth/0000/clean.pdf`, and wait for Completed. They do nothing else to the stack: no deletes and no edits. A rerun gets the earlier upload back as a duplicate. The extracted-fields check skips with a reason until the pipeline creates invoices (Task 18). If the stack is not reachable, every stack test skips and says how to start it.

`e2e/stack/flow.spec.ts` (Task 27) is the full workflow on the real pipeline and model: it uploads two synthetic invoices (`E2E_FLOW_SAMPLES`, default `0007,0012` from `data/synth`, single-page ones, each made unique by a trailer after `%%EOF`) and waits for them, corrects the first invoice with the keyboard (the header fields the extraction left with an open error get their printed value from truth.json, else the customer gets a new name), approves it, finds it with keyword search and checks the hit renders whole (issue counts and match reason, no page error), searches in Hybrid, Meaning and Smart mode, downloads the results CSV and checks the page title after a reload, then uploads a register CSV it writes (both invoices, one total changed) and reconciles it against the first file: exactly one mismatch. The register goes last because its rows are invoices too and would flag the first invoice as a duplicate (an open error that blocks approval). It deletes the three files at the end as the admin eval user (`EVAL_EMAIL` / `EVAL_PASSWORD`, default `eval@docintel.local` and `secrets/eval-password` from `make eval-user`), because `DELETE /files` is admin-only. JUnit for both projects: `PLAYWRIGHT_JUNIT_OUTPUT_FILE=... pnpm exec playwright test --reporter=list,junit` (what `make test-report` runs).

Failures leave a screenshot and a trace in `test-results/` (git-ignored). Open a trace with `pnpm exec playwright show-trace <path>/trace.zip`.

## API types

`src/lib/api-schema.ts` is generated from the API's OpenAPI document and never edited by hand. `src/lib/api-types.ts` holds the shapes the app uses: the contracts §9 additions come straight from the generated file, the older shapes stay hand-written (the generated names differ, and a few generated fields are looser), and `Conforms` checks at the end of the file make `tsc` fail when the two drift apart. Search responses have no schema in the API, so `SearchHit` is hand-written and its summary fields are optional (older servers sent none). `src/lib/types.ts` re-exports `api-types.ts` and derives the small unions the app uses, so the app never imports either file directly.

```bash
make gen-api                                         # from the backend's code (the served document needs a session)
OPENAPI=/path/to/openapi.json pnpm gen:api           # from a saved file
make gen-api OPENAPI=$PWD/openapi.json               # same, from the repo root
```

`gen:api` runs openapi-typescript with root types (named as the backend names its models) into `src/lib/api-schema.ts`, then type-checks the app, so any drift from the API shows up as type errors. The committed `api-schema.ts` was generated on 2026-12-13 and matched the live stack's `/api/v1/openapi.json` (signed in) byte for byte.

## Design notes

- Content Security Policy. `src/proxy.ts` sets a fresh nonce per request in production and a strict policy: scripts only from the app with that nonce (`'strict-dynamic'`), no objects, no framing, `connect-src 'self'`. Styles allow `'unsafe-inline'` because Next's error pages and Radix set inline styles. Caddy adds its own stricter policy to `/api/*` responses. Development skips the nonce, because the dev server and the mock worker need `eval`.
- No PDF parsing in the browser. The app never loads pdf.js or opens an uploaded file. Pages are shown as PNG images that the server rendered inside its sandbox, and evidence boxes are drawn over them in page pixel coordinates.
- One HTTP helper (`src/lib/api.ts`) sends every request with the cookie, turns error bodies into `ApiError(status, code)`, and sends you to `/login` on a 401. Queries retry only network failures and 5xx.
- Uploads use `XMLHttpRequest` (`src/lib/upload.ts`) because `fetch` has no upload progress.
