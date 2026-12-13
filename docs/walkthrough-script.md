# Walkthrough recording script (6 to 8 minutes)

A script for the recorded walkthrough. It uses the app as it is now; the screen labels below were taken from the running stack. The owner records it.

The recorded video, [`walkthrough/walkthrough.mp4`](walkthrough/walkthrough.mp4), follows this script on the live development stack, with short on-screen captions instead of narration. `scripts/record_walkthrough.ts` drives it with Playwright; it shows `compose.private.yaml` for the private-mode part but does not run `scripts/check_private_mode.sh`.

## Before recording

1. Start the stack in the mode you want to show (`make up` with an Anthropic key, or `make up-gpu`; see the [README](../README.md#quick-start)) and wait until `docker compose ps` shows every service healthy.
2. `make demo`. It creates the admin `demo@docintel.local` (password in `secrets/demo-password`), generates the files into `data/demo/<seed>/`, uploads five of them and waits for each to finish. On the development stack with the local model this took about 80 seconds. At the end it prints notes for the presenter. With the default seed (`DEMO_SEED=2026`) they were:

   ```
   digital invoice: INV-2026-0013, field left off the page: subtotal
   three-invoices.pdf: FA-2025-0001: pages 1-1; B-2026-0002: pages 2-2; B-2025-0003: pages 3-3
   register mismatch: B-2026-0002: total 22869.44 in the PDF, 22969.44 in the register
   scanned receipt: CORD validation image
   drag in live: data/demo/2026/upload-live.pdf
   ```

   The numbers and names come from the seed, so they repeat; what the model extracts can vary a little between providers and runs. Keep the printed notes next to you.
3. Sign in at https://localhost:8443 as the demo user in a fresh browser window at 1440 px or wider. Accept the certificate warning before you start recording.
4. Have `data/demo/<seed>/upload-live.pdf` ready in a file manager window for dragging.
5. For the private-mode part, run `scripts/check_private_mode.sh` once beforehand (it builds a separate stack of its own and takes a while) and keep its output in a terminal tab.
6. To record again from scratch: `make demo-clean` (it also erases an `upload-live.pdf` you dragged in), then `make demo`. A second `make demo` without the clean refuses to run, because the second set would duplicate the first.

## Script

### 1. What this is (0:00 to 0:30)

Show the Files screen.

> "This is docintel. It reads invoices, receipts, scans and spreadsheets and turns them into invoice records. A language model does the reading, but it is not trusted: every value has to point at the printed line it came from, and code checks that. Anything doubtful goes to a person. I seeded it with a mixed set: a digital invoice, a scanned receipt, a PDF with three invoices in it, a password-protected PDF and an accounting register."

Point at the list: each file's status, page count and the line under its name ("3 invoices, 3 to review").

### 2. Upload and progress (0:30 to 1:15)

Drag `upload-live.pdf` onto "Drop invoices here" (or press U and choose it).

> "Uploads stream straight into encrypted storage, one key per file. Then a sandbox with no network and no secrets opens the file, works out its real type from the bytes, and renders the pages."

While it runs, open the file. The stage timeline fills in: Checking file, Reading pages, Finding documents, Extracting, Checking, Indexing, each with its duration. Say that every stage is a durable step: if the worker is killed halfway, it resumes from the last finished step.

### 3. A rejected file (1:15 to 1:40)

Back on Files, click the Rejected filter, or point at `locked.pdf`.

> "This one was refused before anything read it: 'Password-protected PDF. Remove the password and upload again.' Macro workbooks, zip bombs and oversized files are refused the same way, each with its reason."

### 4. Splitting a long PDF (1:40 to 2:20)

Open `three-invoices.pdf`. "Documents found" lists three documents with their pages and invoice numbers.

> "One PDF, three invoices. Page counters and invoice numbers decide most boundaries; the model is asked only about the unclear ones."

If a document carries "Split point is uncertain. Check where document starts and ends.", click Fix page ranges: the filmstrip shows every page; clicking a gap starts a new document, clicking a divider joins pages, and "Next uncertain split" steps through the doubtful ones. Cancel without saving.

### 5. Review with evidence (2:20 to 4:00)

Click Review in the sidebar (the number next to it is the queue). Point at "N waiting, open problems first, then oldest", the Problem filter and Download CSV.

First the queue flow. Filter File to `three-invoices.pdf` and click Start reviewing. The header shows "1 of 3". Check the values against the page and press A. If the invoice has open warnings (for example "Where this document starts or ends is uncertain"), the browser asks once, "Approve with 1 open warning?", listing them; accept. The screen moves straight to the next invoice ("1 of 2" now, since the decided one left the queue) with a note "Approved FA-2025-0001".

Then the evidence. Go back to the queue, filter File to `invoice-digital.pdf` and open its invoice.

> "The page is on the left, the values on the right. Focus starts on the first field with a problem, and its evidence is outlined on the page."

- Tab through Supplier, Invoice number and Total. The outline moves with the focus. Click Show all fields to see every box at once, then use the zoom (Fit, `+`, `-`, `0`).
- The null field (the one the notes name as left off the page; here Subtotal). It shows "No value" and the issue "Subtotal was not found. Enter it from the page." What else shows depends on what the model did:
  - If the model offered a number anyway (on the development stack Qwen added up the lines and offered 12428.35), there is a second issue, "The model read the subtotal as “12428.35”. The value read was set aside because it is not in the text it pointed to.", and the field offers "Use 12428.35". Do not press it.

    > "This invoice has no subtotal printed on it. The model offered 12,428.35, but that number appears nowhere on the page, so the system refused to store it. It kept the model's answer aside so you can see what was refused and why. Empty is the right answer here."
  - If the model returned nothing for it, say so: "The subtotal isn't printed, so the model left it empty, and the system did not fill it in either."

  Leave Subtotal empty.
- The ambiguous date. The invoice date warns: "“05/02/2026” could be read day first or month first. Check it against the page." Check the page, then press "Correct as read" (Alt+Y): it records that a person confirmed the value.
- Correct a value. If any field is wrong against the page, type the right value and press Enter; it is saved with the invoice's version, so two reviewers cannot overwrite each other silently.
- Approve. Press A. The browser lists the open Subtotal warnings once ("Approve with 2 open warnings?"); accept. The header now reads Approved, with who and when. Open History (H): Decisions (Approved), Corrections ("Invoice date, Confirmed as read") and Extraction runs, each with the model, the prompt version (the hash of the prompt file under `services/core/src/docintel/ai/prompts/`, also shown by `GET /api/v1/config`), tokens, cost and time.

Then open `receipt-scan.png` from the queue. If the notes say "CORD validation image", it is a real shop receipt: point at the OCR-read page and at the fields a receipt does not print (an invoice number, for one) shown as missing, to fill in or leave, rather than invented. If they say "degraded synthetic invoice scan" (no `data/cord` on this machine, see `eval/README.md` to download it), it is a skewed, blurred scan of an invoice: point at the OCR-read page and the evidence boxes on a scan instead.

### 6. Search (4:00 to 4:50)

Click Search (or press `/`).

- Keyword: type a supplier from the notes (for example "Grégoire"); the PDF's invoice and the register's both come back. Then an invoice number such as "B-2026-0002": the exact matches come first, then near ones. The Match column says how each hit matched.
- Meaning: describe what was bought in other words. The synthetic line items are things like office chairs, routers, consulting hours and maintenance visits, partly in French and German; try your phrase while preparing and use one that finds something.
- Smart: type "invoices over 20000 this year". On the development stack it became the chips "Date from: 1 Jan 2026", "Date to" (today) and "Minimum total: 20,000.00", with the note that smart search read the sentence as filters only. Remove a chip to show they are editable.
- Point at the filter chips (supplier, dates, total range, currency, status) and Download CSV.

### 7. Reconciliation (4:50 to 5:50)

Click Reconcile. Left file `three-invoices.pdf`, right file `register.csv` (type to filter), then Compare.

> "The register says the same three invoices. Two match. One differs: B-2026-0002 is 22,869.44 in the PDF and 22,969.44 in the register, a hundred more. That's the planted mistake."

Point at the summary (3 in all, 1 differs, 2 match, nothing only on one side) and the Differs row with the two totals and the gap. Mention that the register rows are invoices too, but they are not flagged as duplicates of the PDF's invoices: comparing a register with its PDFs is what reconciliation is for. The duplicate check only looks within one kind of source, so it flags a second PDF copy of an invoice, or the same row in two registers.

### 8. Operations (5:50 to 6:30)

Click Operations. Walk through: waiting for review with the oldest, straight-through rate (approved with no person involved), documents by status, "Why documents failed" with the password-protected file, corrections by field, and time per stage at p50 and p95. Cost per document reads "Not recorded" on local models; in cloud mode it shows the cost the API reported.

### 9. Private mode (6:30 to 7:10)

Show `compose.private.yaml` and the output of `scripts/check_private_mode.sh`.

> "Private mode runs everything on this machine. It's enforced twice: the worker has no network route out, and the services refuse to start with a cloud model configured. The check script proves both on a fresh stack: the worker cannot reach the Claude API or any outside address, and starting with the cloud provider fails."

### 10. Evaluation (7:10 to 8:00)

Open `docs/evaluation/REPORT.md`.

Talking points (all from REPORT.md and its summary):

- "On 96 held-out synthetic invoices every document finished. Field F1 runs from 0.85 for customer names to 1.00 for totals and currency, and line items score F1 0.940. Only 0.396 of the invoices have every single field and line right, which is the strict number."
- "On scanned copies of the same invoices that strict number falls to 0.010, almost all through line items. We tuned on clean PDFs only and never iterated on scans before the freeze, and the report says so."
- "On real receipts: CORD totals F1 0.684 on 100 receipts, SROIE totals 0.944 on 347. On CORD the model reads Indonesian 60.000 as sixty, and grounding refuses it, so the field is left empty for a reviewer instead of being stored a thousand times too small."
- "Grounding is a trade-off we measured. With it off, more invoices come out fully right, 0.625 against 0.396, because grounding also refuses some correct values. With it on, wrong values such as quantities that lost their minus sign never reach the database. It did not stop the three invented subtotals here; those were copied from numbers that are printed on the page."
- "Splitting multi-invoice PDFs: boundary F1 0.993 over 67 cut points. Reconciliation: 23 of 24 planted register errors found, with 5 false alarms, all from swapped day and month."
- "A 1000-page PDF went through in about 73 minutes with no failures. On the 4090 the system does just under 9.6 documents a minute with 12 in flight, and a median of just under 20 seconds per document one at a time (95th percentile 83.2 seconds). No cloud model was evaluated; locally there is no price per document."
- "Every receipt goes to review, mostly because receipts lack the fields an invoice must have, and the confidence scores are hand-set, not fitted."

> "Every table in this report was produced by the evaluation script against the running system, through its public API; the summary at the top is written by hand from those tables. Synthetic and real datasets are reported separately, and failed documents stay in the denominator."

End on the README.

## After recording

`make demo-clean` erases every file the demo uploaded (the IDs in `data/demo/uploaded.json`) and any `upload-live.pdf` of the same size, and with them the reconciliation that names them.
