import { expect, test, type Page } from "@playwright/test";
import { open } from "./helpers";

const fileRow = (page: Page, name: string) => page.getByRole("row").filter({ has: page.getByRole("link", { name, exact: true }) });
const stage = (page: Page, label: string) => page.getByRole("list", { name: "Stages" }).getByRole("listitem").filter({ has: page.getByText(label, { exact: true }) });

test.describe("file list", () => {
  test.beforeEach(async ({ page }) => { await open(page, "/files", "Files"); });

  test("shows status, page counts and live progress", async ({ page }) => {
    await expect(page.getByText(/^\d+ in total$/)).toBeVisible();
    const big = fileRow(page, "acme-supplies-2026-q4-statement-run.pdf");
    await expect(big.getByRole("cell").nth(3)).toHaveText("1,000");
    await expect(big).toContainText("Processing");
    await expect(big).toContainText("Reading pages");
    await expect(big).toContainText(/\d+ of 1,000/);
    await expect(big.getByRole("progressbar", { name: "acme-supplies-2026-q4-statement-run.pdf" })).toBeVisible();

    const nw = fileRow(page, "northwind-invoices-nov.pdf");
    await expect(nw).toContainText("Completed with errors");
    await expect(nw.getByRole("cell").nth(3)).toHaveText("9");
    await expect(nw).toContainText("Some documents failed. Open the file to see which.");

    await expect(fileRow(page, "Q3 statements (locked).pdf")).toContainText("Password-protected PDF. Remove the password and upload again.");
    await expect(fileRow(page, "INV-88213 Halden Freight (1).pdf")).toContainText("Duplicate of an earlier upload.");
    // contracts §9 counts: what each file's invoices wait for
    await expect(nw).toContainText("4 invoices, 3 to review, 1 document failed");
    await expect(nw.getByRole("link", { name: "3 to review" })).toHaveAttribute("href", "/review?review_status=needs_review&sort=queue&file_id=f-northwind");
  });

  test("Reprocess appears only on failed and partly failed files, and sends once", async ({ page }) => {
    await expect(page.getByRole("button", { name: "Reprocess northwind-invoices-nov.pdf" })).toBeEnabled();
    await expect(page.getByRole("button", { name: "Reprocess INV-88213 Halden Freight.pdf" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Reprocess Q3 statements (locked).pdf" })).toHaveCount(0);

    const fax = fileRow(page, "fax-receipts-dec.tiff");
    await expect(fax).toContainText("Failed");
    await fax.getByRole("button", { name: "Reprocess fax-receipts-dec.tiff" }).click();
    await expect(fax).toContainText("Processing");
    await expect(fax.getByRole("button", { name: /Reprocess/ })).toHaveCount(0);
  });

  test("status filter shows only that status", async ({ page }) => {
    const filters = page.getByRole("group", { name: "Filter by status" });
    await filters.getByRole("button", { name: "Failed", exact: true }).click();
    await expect(filters.getByRole("button", { name: "Failed", exact: true })).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByText("1 failed")).toBeVisible();
    await expect(page.getByRole("link", { name: "fax-receipts-dec.tiff" })).toBeVisible();
    await expect(page.getByRole("link", { name: "northwind-invoices-nov.pdf" })).toHaveCount(0);
  });

  test("j and k move between files, newest first", async ({ page }) => {
    const first = page.getByRole("link", { name: "scan_0042.jpg" }), second = page.getByRole("link", { name: "lumen-energy-october.pdf" });
    await expect(first).toBeVisible();
    await page.keyboard.press("j");
    await expect(first).toBeFocused();
    await page.keyboard.press("j");
    await expect(second).toBeFocused();
    await page.keyboard.press("k");
    await expect(first).toBeFocused();
  });
});

test.describe("file detail", () => {
  test("a partly failed file: stages, documents and enabled reprocess", async ({ page }) => {
    await open(page, "/files/f-northwind", "northwind-invoices-nov.pdf");
    await expect(page.getByText(/^PDF, 9 pages, /)).toBeVisible();
    for (const s of ["Checking file", "Reading pages", "Finding documents", "Checking", "Indexing"]) await expect(stage(page, s)).toContainText("Done");
    await expect(stage(page, "Extracting")).toContainText("Failed");
    await expect(stage(page, "Extracting")).toContainText("2 attempts");

    const docs = page.getByRole("region", { name: "Documents found" }).getByRole("row");
    await expect(docs).toHaveCount(5); // header + 4
    await expect(docs.nth(1)).toContainText("1–2");
    await expect(docs.nth(2)).toContainText("The model declined to read this document. Open its empty invoice to enter the values from the page.");
    await expect(docs.nth(4)).toContainText("Split point is uncertain.");
    // each document shows its invoice; the refused one has an empty invoice to fill in (contracts §9)
    await expect(docs.nth(1).getByRole("link", { name: "BOS-20417" })).toBeVisible();
    await expect(docs.nth(2).getByRole("link", { name: "No invoice number" })).toHaveAttribute("href", "/invoices/inv-nw-3");
    await expect(docs.nth(3)).toContainText("1 error, 3 warnings");
    await expect(page.getByRole("link", { name: "Review the 3 that need it" })).toHaveAttribute("href", "/review?review_status=needs_review&sort=queue&file_id=f-northwind");

    await page.getByText("Run log").click();
    await expect(page.getByRole("row").filter({ hasText: "Document 2" }).first()).toContainText("Failed");

    const failed = page.getByRole("button", { name: "Reprocess failed" });
    await expect(failed).toBeEnabled();
    await expect(page.getByRole("button", { name: "Rerun all" })).toBeEnabled();
    await expect(page.getByRole("button", { name: "Fix page ranges" })).toBeEnabled();
    await failed.click();
    await expect(page.getByText("Each document can be reviewed as soon as it is done", { exact: false })).toBeVisible();
    // while it runs no action can apply, so none is shown
    await expect(page.getByRole("button", { name: "Reprocess failed" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Rerun all" })).toHaveCount(0);
    await expect(page.getByText(/run 2$/)).toBeVisible();
  });

  test("a rejected file cannot be reprocessed and says why", async ({ page }) => {
    await open(page, "/files", "Files");
    await page.getByRole("link", { name: "Q3 statements (locked).pdf" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Q3 statements (locked).pdf" })).toBeVisible();
    await expect(page.getByRole("main").getByText("Rejected", { exact: true })).toBeVisible();
    await expect(page.getByText("Password-protected PDF. Remove the password and upload again.").first()).toBeVisible();
    await expect(stage(page, "Checking file")).toContainText("Failed");
    await expect(page.getByText("The file was not opened, so no documents were found.")).toBeVisible();
    await expect(page.getByRole("button", { name: "Reprocess failed" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Rerun all" })).toHaveCount(0);
  });

  test("a completed file: nothing failed to reprocess, rerun allowed, invoice opens", async ({ page }) => {
    await open(page, "/files/f-halden", "INV-88213 Halden Freight.pdf");
    await expect(page.getByText(/^PDF, 1 page, /)).toBeVisible();
    await expect(page.getByRole("button", { name: "Reprocess failed" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Rerun all" })).toBeEnabled();
    await page.getByRole("region", { name: "Documents found" }).getByRole("link", { name: "INV-88213" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "INV-88213" })).toBeVisible();
  });

  test("a file still processing disables every action", async ({ page }) => {
    await open(page, "/files", "Files");
    await page.getByRole("link", { name: "acme-supplies-2026-q4-statement-run.pdf" }).click();
    await expect(page.getByText(/Reading pages, [\d,]+ of 1,000 pages read/)).toBeVisible();
    await expect(stage(page, "Reading pages")).toContainText("Running");
    await expect(page.getByRole("button", { name: "Reprocess failed" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Rerun all" })).toHaveCount(0);
  });

  test("a spreadsheet lists its invoices instead of page ranges", async ({ page }) => {
    await open(page, "/files/f-register", "supplier-register-2026.xlsx");
    await expect(page.getByRole("heading", { name: "Invoices from this spreadsheet" })).toBeVisible();
    await expect(page.getByRole("row").filter({ hasText: "FJ-0932" })).toContainText("Fenwick Joinery Ltd");
    await expect(stage(page, "Finding documents")).toContainText("Not needed");
  });
});
