import { readFile } from "node:fs/promises";
import { expect, test, type Page } from "@playwright/test";
import { mockBeforeLoad, open, recordDialogs } from "./helpers";

// UI fix round 2 (ruling R50): the review workflow, end to end against the mock API.
// Northwind's needs-review invoices, oldest first: inv-nw-3 (empty, refused), inv-nw-4 (Kestrel), inv-nw-7 (Corvid).

const field = (page: Page, name: string) => page.getByRole("textbox", { name, exact: true });
const NW_QUEUE = "/review?review_status=needs_review&sort=queue&file_id=f-northwind";

test("review queue: open problems first then oldest, filters, and reject-and-next carries the status line", async ({ page }) => {
  await open(page, "/review", "Review queue");
  await expect(page.getByText(/^\d+ waiting, open problems first, then oldest$/)).toBeVisible();
  const nav = page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: /^Review/ });
  await expect(nav).toContainText("4"); // the count in the nav

  await page.getByLabel("File").selectOption({ label: "northwind-invoices-nov.pdf" });
  await expect(page).toHaveURL(/file_id=f-northwind/);
  await expect(page.getByText("3 waiting, open problems first, then oldest")).toBeVisible();
  const rows = page.getByRole("row");
  await expect(rows.nth(1)).toContainText("No invoice number");
  await expect(rows.nth(2)).toContainText("KFM-2026-1187");
  await expect(rows.nth(2)).toContainText("1 error, 3 warnings");
  await page.getByLabel("Problem").selectOption({ label: "Uncertain split" });
  await expect(page.getByText("1 waiting, open problems first, then oldest")).toBeVisible();
  await page.getByLabel("Problem").selectOption({ label: "Any problem" });

  await page.getByRole("link", { name: "KFM-2026-1187" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "KFM-2026-1187" })).toBeVisible();
  const queue = page.getByRole("navigation", { name: "Queue" });
  await expect(queue).toContainText("2 of 3");
  await page.getByRole("button", { name: /^Reject/ }).click();
  await page.getByRole("dialog", { name: "Reject this invoice" }).getByRole("button", { name: "Reject" }).click();
  // the decided invoice leaves the queue: the next one moves up into position 2
  await expect(page.getByRole("heading", { level: 1, name: "No invoice number" })).toBeVisible();
  await expect(page).toHaveURL(/\/invoices\/inv-nw-7\?/);
  await expect(page.getByRole("navigation", { name: "Queue" })).toContainText("2 of 2");
  await expect(page.getByRole("status").filter({ hasText: "Rejected KFM-2026-1187" })).toBeVisible();
  await page.keyboard.press("Escape"); // leave the field focus-on-open chose
  await page.keyboard.press("p");
  await expect(page).toHaveURL(/\/invoices\/inv-nw-3\?/);
  await expect(page.getByRole("navigation", { name: "Queue" })).toContainText("1 of 2");
});

test("keyboard loop: focus lands on the problem, Enter saves, Ctrl+Enter saves, approves (with the warnings acknowledged) and moves on", async ({ page }) => {
  const dialogs = recordDialogs(page, true);
  await open(page, NW_QUEUE, "Review queue");
  await page.getByRole("link", { name: "KFM-2026-1187" }).click();
  const amount = field(page, "Line 4 amount");
  await expect(amount).toBeFocused();
  await amount.fill("420.00");
  await page.keyboard.press("Control+Enter");
  await expect.poll(() => dialogs.map((d) => d.message.split("\n")[0])).toEqual(["Approve with 3 open warnings?"]);
  expect(dialogs[0]!.message).toContain("Subtotal plus tax is 2,587.68, but the total reads 2,867.68.");
  await expect(page.getByRole("heading", { level: 1, name: "No invoice number" })).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "Approved KFM-2026-1187" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Queue" })).toContainText("2 of 2");
  // . and , walk the fields that have issues
  await expect(field(page, "Invoice number")).toBeFocused();
  await page.keyboard.press("Escape");
  await page.keyboard.press(".");
  await expect(field(page, "Invoice number")).toBeFocused();
  await page.keyboard.press("Escape");
  await page.keyboard.press(",");
  await expect(field(page, "Total")).toBeFocused();
});

test("keyboard shortcuts can be turned off, and stay off", async ({ page }) => {
  await open(page, "/invoices/inv-nw-4", "KFM-2026-1187");
  await page.keyboard.press("Escape");
  await page.keyboard.press("Escape");
  const toggle = page.getByRole("button", { name: "Keyboard shortcuts" });
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
  await expect(page.getByText("history", { exact: true })).toHaveCount(0); // the key legend for single keys is gone
  await page.locator("body").click({ position: { x: 5, y: 400 } });
  await page.keyboard.press("h");
  await expect(page.getByRole("dialog", { name: "History" })).toBeHidden();
  await page.keyboard.press("/");
  await expect(page).toHaveURL(/\/invoices\/inv-nw-4$/);

  await page.reload();
  await expect(page.getByRole("button", { name: "Keyboard shortcuts" })).toHaveAttribute("aria-pressed", "false");
  await page.getByRole("button", { name: "Keyboard shortcuts" }).click();
  await page.locator("body").click({ position: { x: 5, y: 400 } });
  await page.keyboard.press("h");
  await expect(page.getByRole("dialog", { name: "History" })).toBeVisible();
});

test("correct as read: a checked value keeps its value, loses its doubt, and History says so", async ({ page }) => {
  await open(page, "/invoices/inv-nw-4", "KFM-2026-1187");
  await page.getByRole("button", { name: "Correct as read" }).click();
  await expect(page.getByRole("status")).toHaveText(/^Saved supplier as read at /);
  await expect(field(page, "Supplier")).toHaveValue("Kestrel Facilities Management");
  await expect(field(page, "Supplier")).toHaveAccessibleDescription(/Corrected by a person/);
  await expect(page.getByRole("region", { name: "Issues" }).getByText("1 error, 2 warnings, 1 resolved")).toBeVisible();
  await page.getByRole("button", { name: /History/ }).click();
  await expect(page.getByRole("dialog", { name: "History" })).toContainText("Confirmed as read: Kestrel Facilities Management");
});

test("Alt+Y in a doubtful field confirms it too", async ({ page }) => {
  await open(page, "/invoices/inv-nw-4", "KFM-2026-1187");
  await field(page, "Supplier").focus();
  await page.keyboard.press("Alt+KeyY");
  await expect(page.getByRole("status")).toHaveText(/^Saved supplier as read at /);
});

test("phone layout at 390px: no sideways scroll, and the menu opens the nav", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  for (const [path, h1] of [["/files", "Files"], ["/review", "Review queue"], ["/invoices/inv-nw-4", "KFM-2026-1187"], ["/search", "Search"], ["/reconcile", "Reconcile"], ["/operations", "Operations"]] as const) {
    await open(page, path, h1);
    await page.waitForLoadState("load");
    expect(await page.evaluate(() => document.documentElement.scrollWidth), path).toBeLessThanOrEqual(390);
  }
  await expect(page.getByRole("navigation", { name: "Main" })).toBeHidden();
  await page.getByRole("button", { name: "Menu" }).click();
  const menu = page.getByRole("dialog", { name: "Menu" });
  await expect(menu.getByRole("navigation", { name: "Main" })).toBeVisible();
  await menu.getByRole("link", { name: /^Files/ }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Files" })).toBeVisible();
  await expect(menu).toBeHidden();
});

test("zoom: the page grows, the evidence box stays on its text, and the choice is remembered", async ({ page }) => {
  await open(page, "/invoices/inv-nw-4", "KFM-2026-1187");
  const image = page.getByRole("img", { name: "Page 1 of 3 of the document" });
  const fit = (await image.boundingBox())!.width;
  await page.getByRole("button", { name: "Go to supplier" }).click();
  await page.getByRole("button", { name: "Zoom in" }).click();
  await expect(page.getByRole("button", { name: /^Zoom 150%/ })).toBeVisible();
  await expect.poll(async () => (await image.boundingBox())!.width).toBeGreaterThan(fit * 1.4);
  const [b, img] = [(await page.locator("svg [data-evidence]").boundingBox())!, (await image.boundingBox())!];
  expect(b.x).toBeGreaterThanOrEqual(img.x);
  expect(b.x + b.width).toBeLessThan(img.x + img.width * 0.6); // the supplier name is still top left of the page

  await page.reload();
  await expect(page.getByRole("button", { name: /^Zoom 150%/ })).toBeVisible();
  await page.keyboard.press("Escape");
  await page.keyboard.press("Escape");
  await page.keyboard.press("0");
  await expect(page.getByRole("button", { name: /^Zoom Fit/ })).toBeVisible();
});

test("show all fields draws every box; clicking one focuses its field", async ({ page }) => {
  await open(page, "/invoices/inv-nw-4", "KFM-2026-1187");
  await page.getByRole("button", { name: "Show all fields" }).click();
  await expect(page.locator("svg [data-field-box]").first()).toBeVisible();
  await page.locator('svg [data-field-box="invoice_number"]').click();
  await expect(field(page, "Invoice number")).toBeFocused();
});

test("filmstrip: fix page ranges by looking at the pages", async ({ page }) => {
  await open(page, "/files/f-northwind", "northwind-invoices-nov.pdf");
  await page.getByRole("button", { name: "Fix page ranges" }).click();
  const dialog = page.getByRole("dialog", { name: "Fix page ranges" });
  const strip = dialog.getByRole("group", { name: "Pages of the file" });
  await expect(strip.getByRole("listitem")).toHaveCount(9);
  await expect(dialog.getByRole("button", { name: "Save page ranges" })).toBeDisabled();
  // the uncertain split (document 4 starts at page 7) is one click away
  await dialog.getByRole("button", { name: "Next uncertain split" }).click();
  await expect(dialog.getByRole("button", { name: "Join page 7 to the document before it" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(dialog).toContainText("3 documents. Read again: document 3 (pages 4–6), document 4 (pages 7–9), and any new ranges.");
  await expect(dialog).toContainText("A document whose range changes is deleted with its invoice");
  await dialog.getByText("Edit as text").click();
  await expect(dialog.getByLabel("Page ranges")).toHaveValue("1-2, 3, 4-9");
  await dialog.getByRole("button", { name: "Save page ranges" }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByRole("region", { name: "Documents found" }).getByRole("row")).toHaveCount(4); // header + 3
});

test("Check the split opens the filmstrip at the document; changing a reviewed document needs a tick", async ({ page }) => {
  await open(page, "/invoices/inv-nw-7", "No invoice number");
  await page.getByRole("button", { name: /^Reject/ }).click();
  await page.getByRole("dialog", { name: "Reject this invoice" }).getByRole("button", { name: "Reject" }).click();
  await expect(page.getByRole("status")).toHaveText("Rejected");
  await page.getByRole("link", { name: "Check the split" }).click();
  const dialog = page.getByRole("dialog", { name: "Fix page ranges" });
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "Join page 7 to the document before it" }).click();
  const save = dialog.getByRole("button", { name: "Save page ranges" });
  await expect(save).toBeDisabled();
  await dialog.getByRole("checkbox").check(); // "1 changed document has a reviewed invoice"
  await expect(save).toBeEnabled();
});

test("CSV of the listed rows: the queue and search results", async ({ page }) => {
  await open(page, NW_QUEUE, "Review queue");
  const [dl] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Download CSV" }).click()]);
  expect(dl.suggestedFilename()).toBe("review-queue.csv");
  const csv = await readFile((await dl.path())!, "utf8");
  const lines = csv.replace(/^﻿/, "").trim().split("\r\n");
  expect(lines[0]).toBe("Invoice number,Supplier,Invoice date,Currency,Total,File,Errors,Warnings,Received");
  expect(lines).toHaveLength(4);
  expect(lines[2]).toMatch(/^KFM-2026-1187,Kestrel Facilities Management,2026-11-14,GBP,2867.68,northwind-invoices-nov.pdf,1,3,/);

  await open(page, "/search?q=toner&mode=keyword", "Search");
  const [dl2] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Download CSV" }).click()]);
  expect((await readFile((await dl2.path())!, "utf8")).split("\r\n")[1]).toMatch(/^BOS-20417,Brightline Office Supply Ltd,/);
});

test("a refused document has an empty invoice to fill in, and its pages can be viewed from the file", async ({ page }) => {
  await open(page, "/files/f-northwind", "northwind-invoices-nov.pdf");
  await page.getByRole("button", { name: "View pages of document 2" }).click();
  const pages = page.getByRole("dialog", { name: "Document 2, page 3" });
  await expect(pages.getByRole("img", { name: "Page 1 of 1 of the document" })).toBeVisible();
  await pages.getByRole("button", { name: "Close pages" }).click();

  await page.getByRole("region", { name: "Documents found" }).getByRole("row").nth(2).getByRole("link", { name: "No invoice number" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "No invoice number" })).toBeVisible();
  await expect(page.getByText("The model declined to read this document, so every value is empty. Enter them from the page.")).toBeVisible();
  await expect(page.getByRole("link", { name: /northwind-invoices-nov\.pdf, document 2 of 4/ })).toBeVisible();
  await expect(page.getByRole("img", { name: "Page 1 of 1 of the document" })).toBeVisible();
});

test("Rerun all says what it costs and what happens to reviewed work before it runs", async ({ page }) => {
  await open(page, "/files/f-northwind", "northwind-invoices-nov.pdf");
  await page.getByRole("button", { name: "Rerun all" }).click();
  const dialog = page.getByRole("dialog", { name: "Extract all 4 documents again?" });
  await expect(dialog).toContainText("Values a person corrected are kept. 0 approved and 0 rejected invoices have a decision.");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText(/run 2$/)).toHaveCount(0);
  await page.getByRole("button", { name: "Rerun all" }).click();
  await page.getByRole("dialog", { name: "Extract all 4 documents again?" }).getByRole("button", { name: "Extract all again" }).click();
  await expect(page.getByText(/run 2$/)).toBeVisible();
});

test("a duplicate opens side by side and can be rejected as a duplicate", async ({ page }) => {
  await open(page, "/invoices/inv-reg-kfm-2", "KFM 2026 1187");
  await expect(page.getByRole("region", { name: "Issues" }).getByText("Another invoice has the same supplier and invoice number.")).toBeVisible();
  await page.getByRole("button", { name: "Compare" }).click();
  const dialog = page.getByRole("dialog", { name: "Possible duplicate" });
  await expect(dialog.getByRole("row", { name: /^Invoice number/ })).toContainText("KFM 2026 1187KFM-2026-1187");
  await dialog.getByRole("button", { name: "Reject this one as a duplicate" }).click();
  await expect(page.getByText(/^Rejected by .*\. Reason: Duplicate of KFM-2026-1187$/)).toBeVisible();
});

test("files: a name filter looks through every file; a finished file is announced", async ({ page }) => {
  await open(page, "/files", "Files");
  // scan_0042.jpg is queued and finishes within seconds in the mock
  await expect(page.getByRole("status").filter({ hasText: "scan_0042.jpg finished" })).toBeVisible({ timeout: 30_000 });
  await expect.poll(() => page.title()).toMatch(/^\(\d+ finished\) /);
  await page.getByLabel("Filter by file name").fill("register");
  await expect(page.getByText("2 files match “register”")).toBeVisible();
  await expect(page.getByRole("link", { name: "supplier-register-2025.xlsx" })).toBeVisible();
});

test("quick search from any screen, and the supplier links to its other invoices", async ({ page }) => {
  await open(page, "/invoices/inv-nw-1", "BOS-20417");
  await page.getByRole("link", { name: "Brightline Office Supply Ltd" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Search" })).toBeVisible();
  await expect(page.getByRole("group", { name: "Filters" }).getByRole("button", { name: "Supplier: Brightline Office Supply Ltd" })).toBeVisible();
  await open(page, "/files", "Files");
  await page.keyboard.press("/");
  await expect(page.getByRole("searchbox", { name: "Quick search" })).toBeFocused();
  await page.keyboard.type("toner");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("region", { name: "Results" }).getByRole("link", { name: "BOS-20417" }).first()).toBeVisible();
  await expect(page).toHaveURL(/\/search\?q=toner/);
});

test("a 1,000-page file: the filmstrip loads only the pages near the view and steps to an uncertain split", async ({ page }) => {
  await mockBeforeLoad(page, (m) => {
    const docs = Array.from({ length: 250 }, (_, i) => ({ id: `d-big-${i}`, page_from: i * 4 + 1, page_to: i * 4 + 4, status: "completed", error_code: null, invoice_id: null, uncertain_split: i === 125 }));
    const big = { id: "f-big", original_name: "statement-run-1000.pdf", kind: "pdf", size_bytes: 200_000_000, status: "completed", error_code: null, page_count: 1000, pages_done: 1000,
      current_stage: null, duplicate_of: null, created_at: "2026-12-13T08:00:00Z", updated_at: "2026-12-13T09:00:00Z", stages: [], documents: docs, run_no: 1,
      invoice_counts: { total: 0, needs_review: 0, approved: 0, rejected: 0 }, documents_failed: 0 };
    m.worker.use(
      m.http.get("/api/v1/files/f-big", () => m.HttpResponse.json(big)),
      m.http.get("/api/v1/files/f-big/pages/:n/image", () => new m.HttpResponse('<svg xmlns="http://www.w3.org/2000/svg" width="124" height="175"/>', { headers: { "Content-Type": "image/svg+xml" } })),
    );
  }, null);
  const images = new Set<string>();
  page.on("request", (r) => { const n = /\/files\/f-big\/pages\/(\d+)\/image/.exec(r.url())?.[1]; if (n) images.add(n); });
  await open(page, "/files/f-big", "statement-run-1000.pdf");
  await page.getByRole("button", { name: "Fix page ranges" }).click();
  const dialog = page.getByRole("dialog", { name: "Fix page ranges" });
  await expect(dialog.getByRole("group", { name: "Pages of the file" }).getByRole("listitem")).toHaveCount(1000);
  await page.waitForTimeout(500);
  expect(images.size).toBeGreaterThan(0);
  expect(images.size).toBeLessThan(200); // not 1,000 full-size page images
  await dialog.getByRole("button", { name: "Next uncertain split" }).click();
  await expect(dialog.getByRole("button", { name: "Join page 501 to the document before it" })).toBeFocused();
  await page.waitForTimeout(500);
  expect(images.has("501")).toBe(true); // the pages around the split were loaded when it came into view
  expect(images.size).toBeLessThan(400);
});

test("at 1024 px the tables fit: no sideways scroll on files, file detail, search results or a comparison", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  const fits = async (where: string) => {
    const over = await page.evaluate(() => [document.documentElement, ...document.querySelectorAll<HTMLElement>(".overflow-x-auto")]
      .filter((e) => e.scrollWidth > e.clientWidth + 1).map((e) => `${e.className.slice(0, 40)} ${e.scrollWidth}>${e.clientWidth}`));
    expect(over, where).toEqual([]);
  };
  await open(page, "/files", "Files");
  await expect(page.getByRole("link", { name: "northwind-invoices-nov.pdf" })).toBeVisible();
  await fits("files");
  await open(page, "/files/f-northwind", "northwind-invoices-nov.pdf");
  await expect(page.getByRole("list", { name: "Stages" })).toBeVisible();
  await fits("file detail");
  await open(page, "/search?q=KFM-2026-1187&mode=keyword", "Search");
  await expect(page.getByRole("region", { name: "Results" })).toBeVisible();
  await fits("search");
  await open(page, "/reconcile", "Reconcile");
  await page.getByLabel("Left file").fill("northwind-invoices-nov.pdf");
  await page.getByLabel("Right file").fill("supplier-register-2026.xlsx");
  await page.getByRole("button", { name: "Compare" }).click();
  await expect(page.getByRole("group", { name: /^Summary/ })).toBeVisible();
  await fits("reconcile");
});

// --- UI fix round 3: what the milestone review found on real data -----------------------------------------

test("C1: search survives hits without issue_counts, file_id or created_at (servers before the fix)", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await mockBeforeLoad(page, (m) => {
    m.worker.use(m.http.get("/api/v1/search", () => m.HttpResponse.json({
      items: [{ id: "inv-nw-4", document_id: "d-nw-4", document_type: "invoice", invoice_number: "KFM-2026-1187", invoice_date: "2026-11-14", supplier_name: "Kestrel Facilities Management",
        customer_name: "Northwind Finance Ltd", total: "2867.68", currency: "GBP", review_status: "needs_review", needs_review: true, version: 2, matched: "keyword" }],
      total: 1, parsed: null,
    })));
  }, null);
  await open(page, "/search?q=kestrel&mode=keyword", "Search");
  const row = page.getByRole("region", { name: "Results" }).getByRole("row").filter({ hasText: "KFM-2026-1187" });
  await expect(row).toContainText("Has your words");
  await expect(row.getByLabel("Not known")).toHaveText("–");
  const [dl] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Download CSV" }).click()]);
  expect((await readFile((await dl.path())!, "utf8")).split("\r\n")[1]).toBe("KFM-2026-1187,Kestrel Facilities Management,2026-11-14,GBP,2867.68,Needs review,,,Has your words");
  expect(errors).toEqual([]);
});

test("FS1 A3: a filters-only search survives hits with null issue_counts and no matched key", async ({ page }) => {
  // Task 27 C3: "reading 'error'" on /search in 2 of 7 stack runs (the C1 shape on a pre-round-3 image).
  // "Show invoices that need review" is the filters-only path; a hit as bare as a freshly indexed one.
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await mockBeforeLoad(page, (m) => {
    m.worker.use(m.http.get("/api/v1/search", () => m.HttpResponse.json({
      items: [{ id: "inv-new", document_id: "d-new", document_type: "invoice", invoice_number: null, invoice_date: null, supplier_name: null,
        customer_name: null, total: null, currency: null, review_status: "needs_review", needs_review: true, version: 1, issue_counts: null }],
      total: 1, parsed: null,
    })));
  }, null);
  await open(page, "/search", "Search");
  await page.getByRole("button", { name: "Show invoices that need review" }).click();
  const row = page.getByRole("region", { name: "Results" }).getByRole("row").filter({ hasText: "No invoice number" });
  await expect(row).toContainText("Fits the filters");
  await expect(row.getByLabel("Not known")).toHaveText("–");
  const [dl] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Download CSV" }).click()]);
  expect((await readFile((await dl.path())!, "utf8")).split("\r\n")[1]).toBe(",,,,,Needs review,,,Fits the filters");
  expect(errors).toEqual([]);
});

test("C1: every search hit carries the full invoice summary (as the fixed server does)", async ({ page }) => {
  const hits: Record<string, unknown>[] = [];
  page.on("response", async (r) => { if (r.url().includes("/api/v1/search?")) hits.push(...((await r.json()) as { items: Record<string, unknown>[] }).items); });
  await open(page, "/search?q=cleaning&mode=hybrid", "Search");
  await expect(page.getByRole("region", { name: "Results" })).toBeVisible();
  expect(hits.length).toBeGreaterThan(0);
  for (const h of hits) for (const k of ["issue_counts", "file_id", "created_at", "version", "review_status"]) expect(h, k).toHaveProperty(k);
});

test("C2: three decisions in a row drain the queue, the position stays right, and the nav count agrees with Operations", async ({ page }) => {
  const dialogs = recordDialogs(page, true);
  await open(page, "/review", "Review queue");
  const nav = page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: /^Review/ });
  await expect(nav).toContainText("4");
  await page.getByLabel("File").selectOption({ label: "northwind-invoices-nov.pdf" });
  await expect(page.getByText("3 waiting, open problems first, then oldest")).toBeVisible();
  await page.getByRole("link", { name: "Start reviewing" }).click();
  const queue = page.getByRole("navigation", { name: "Queue" });
  const reject = async () => {
    await page.getByRole("button", { name: /^Reject/ }).click();
    await page.getByRole("dialog", { name: "Reject this invoice" }).getByRole("button", { name: "Reject" }).click();
  };
  await expect(queue).toContainText("1 of 3");
  await reject();
  await expect(queue).toContainText("1 of 2");
  await expect(page.getByRole("button", { name: "Previous in queue" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Next in queue" })).toBeEnabled();
  await reject();
  await expect(queue).toContainText("1 of 1");
  await reject();
  // the last one: back to the queue, which is empty for this file
  await expect(page.getByRole("heading", { level: 1, name: "Review queue" })).toBeVisible();
  await expect(page.getByText("Nothing waiting matches these filters.")).toBeVisible();
  await expect(page).not.toHaveURL(/pos=-/);
  await expect(nav).toContainText("1");
  await nav.click(); // the unfiltered queue
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Operations" }).click();
  await expect(page.getByRole("term").filter({ hasText: /^Waiting for review$/ }).locator("xpath=following-sibling::dd[1]")).toHaveText("1");
  expect(dialogs).toEqual([]);
});

test("C2: an approved invoice that an edit sends back to review comes back into the queue", async ({ page }) => {
  await open(page, "/invoices/inv-halden", "INV-88213");
  const nav = page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: /^Review/ });
  await expect(nav).toContainText("4");
  await page.getByRole("button", { name: /^Edit/ }).click();
  await field(page, "Customer").fill("Northwind Finance Limited");
  await field(page, "Customer").press("Enter");
  await expect(page.getByRole("status").filter({ hasText: /^Saved customer/ })).toBeVisible();
  await expect(page.locator("h1 + span").getByText("Needs review", { exact: true })).toBeVisible();
  await expect(nav).toContainText("5");
  await nav.click();
  await expect(page.getByRole("link", { name: "INV-88213" })).toBeVisible(); // no open issue, yet waiting for a decision
});

test("I1: every screen has its own title, also on a hard load", async ({ page }) => {
  for (const [path, h1, title] of [
    ["/files", "Files", "Files – Docintel"], ["/review", "Review queue", "Review queue – Docintel"], ["/search", "Search", "Search – Docintel"],
    ["/reconcile", "Reconcile", "Reconcile – Docintel"], ["/operations", "Operations", "Operations – Docintel"],
    ["/files/f-northwind", "northwind-invoices-nov.pdf", "northwind-invoices-nov.pdf – Docintel"], ["/invoices/inv-nw-4", "KFM-2026-1187", "KFM-2026-1187 – Docintel"],
    ["/invoices/nope", "Invoice not found", "Invoice not found – Docintel"], ["/no-such-page", "Page not found", "Page not found – Docintel"],
  ] as const) {
    await open(page, path, h1);
    await page.reload();
    await expect(page.getByRole("heading", { level: 1, name: h1 })).toBeVisible();
    await expect(page).toHaveTitle(title);
  }
  await open(page, "/login", "Sign in");
  await expect(page).toHaveTitle("Sign in – Docintel");
});

test("I4: a filmstrip thumbnail opens its page large, with zoom, and closing it keeps the filmstrip open", async ({ page }) => {
  await open(page, "/files/f-northwind", "northwind-invoices-nov.pdf");
  await page.getByRole("button", { name: "Fix page ranges" }).click();
  const strip = page.getByRole("dialog", { name: "Fix page ranges" });
  await strip.getByRole("button", { name: "Open page 7 large" }).click();
  const large = page.getByRole("dialog", { name: "Page 7 of 9" });
  await expect(large.getByRole("img", { name: "Page 7 of 9 of the document" })).toBeVisible();
  await large.getByRole("button", { name: "Zoom in" }).click();
  await expect(large.getByRole("button", { name: /^Zoom 150%/ })).toBeVisible();
  await large.getByRole("button", { name: "Close pages" }).click();
  await expect(large).toBeHidden();
  await expect(strip).toBeVisible();
  await page.evaluate(() => localStorage.clear());
});
