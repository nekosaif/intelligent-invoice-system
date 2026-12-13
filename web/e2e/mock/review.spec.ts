import { expect, test, type Page } from "@playwright/test";
import { mockBeforeLoad, open } from "./helpers";

// inv-nw-4 (Kestrel): version 2, needs review, pages 4-6 of f-northwind, one open error and three warnings.
const KESTREL = "/invoices/inv-nw-4";
const field = (page: Page, name: string) => page.getByRole("textbox", { name, exact: true });

/** If-Match of every write to this invoice, in order. */
function ifMatches(page: Page) {
  const seen: string[] = [];
  page.on("request", (r) => {
    if (/\/api\/v1\/invoices\/[^/]+(\/(approve|reject))?$/.test(r.url()) && r.method() !== "GET") seen.push(`${r.method()} ${r.url().split("/").pop()} ${r.headers()["if-match"]}`);
  });
  return seen;
}

test("fields, confidence and issues are shown", async ({ page }) => {
  await open(page, KESTREL, "KFM-2026-1187");
  await expect(page.getByText("Kestrel Facilities Management, GBP 2,867.68, Invoice, pages 4–6 of the file")).toBeVisible();
  await expect(page.getByRole("main").getByText("Needs review", { exact: true })).toBeVisible();
  await expect(field(page, "Invoice number")).toHaveValue("KFM-2026-1187");
  await expect(field(page, "Supplier")).toHaveValue("Kestrel Facilities Management");
  await expect(field(page, "Total")).toHaveValue("2867.68");
  // the reasons come from signals, the issue sentence from code + details (the API sends "supplier_name confidence 0.58 is below 0.85")
  await expect(field(page, "Supplier")).toHaveAccessibleDescription(/Low confidence 58%.*Read as “Kestre1 Facilities Managment”.*Second read disagreed.*Supplier is uncertain \(confidence 58%, review below 85%\)\. Check it against the page\./);
  await expect(page.getByText("supplier_name confidence")).toHaveCount(0);

  const issues = page.getByRole("region", { name: "Issues" });
  await expect(issues.getByText("1 error, 3 warnings")).toBeVisible();
  await expect(issues.getByRole("listitem")).toHaveCount(4);
  await expect(issues.getByRole("listitem").first()).toContainText("Line 4: 1 × 420.00 is 420.00, but the amount reads 240.00.");
  await issues.getByRole("button", { name: "Go to line 4 amount" }).click();
  await expect(field(page, "Line 4 amount")).toBeFocused();
});

test("focusing a field highlights its evidence on the page image", async ({ page }) => {
  await open(page, KESTREL, "KFM-2026-1187");
  const image = page.getByRole("img", { name: "Page 1 of 3 of the document" });
  await expect(image).toBeVisible();
  // on open the first field with an error has focus: line 4's amount, boxed on the page
  await expect(field(page, "Line 4 amount")).toBeFocused();
  await expect(page.getByText("Line 4, highlighted below")).toBeVisible();

  await page.getByRole("button", { name: "Go to supplier" }).click();
  await expect(field(page, "Supplier")).toBeFocused();
  await expect(page.getByText("Supplier, highlighted below")).toBeVisible();
  const box = page.locator("svg [data-evidence]"); // drawn, aria-hidden: no role to find it by
  await expect(box).toHaveCount(1);
  const [b, img] = [await box.boundingBox(), await image.boundingBox()];
  expect(b && img).toBeTruthy();
  // the supplier name sits top left of page 1
  expect(b!.x).toBeGreaterThanOrEqual(img!.x);
  expect(b!.y).toBeGreaterThanOrEqual(img!.y);
  expect(b!.x + b!.width).toBeLessThan(img!.x + img!.width * 0.6);
  expect(b!.y + b!.height).toBeLessThan(img!.y + img!.height / 4);

  // The totals are on page 2: focusing Total turns the page.
  await field(page, "Total").focus();
  await expect(page.getByText("Page 2 of 3")).toBeVisible();
  await expect(page.getByRole("img", { name: "Page 2 of 3 of the document" })).toBeVisible();
  await expect(page.getByText("Total, highlighted below")).toBeVisible();
  await expect(box).toHaveCount(1);
});

test("edit, Enter saves with If-Match, and the next save carries the bumped version", async ({ page }) => {
  const writes = ifMatches(page);
  await open(page, KESTREL, "KFM-2026-1187");
  const supplier = field(page, "Supplier");
  await supplier.fill("Kestrel Facilities Mgmt");
  await expect(page.getByText("1 unsaved change.", { exact: false })).toBeVisible();
  await supplier.press("Enter");
  await expect(page.getByRole("status")).toHaveText(/^Saved supplier at [\d:]+$/);
  await expect(supplier).toHaveValue("Kestrel Facilities Mgmt");
  await expect(supplier).toHaveAccessibleDescription(/Corrected by a person/);
  // the save re-validated: the low-confidence warning on the supplier is gone
  await expect(page.getByText("1 error, 2 warnings, 1 resolved")).toBeVisible();

  const customer = field(page, "Customer");
  await customer.fill("Northwind Finance Limited");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByRole("status")).toHaveText(/^Saved customer at /);
  expect(writes).toEqual(["PATCH inv-nw-4 2", "PATCH inv-nw-4 3"]);

  await page.getByRole("button", { name: /History/ }).click();
  const history = page.getByRole("dialog", { name: "History" });
  await expect(history.getByRole("row").filter({ hasText: "Supplier" })).toContainText("Kestrel Facilities Mgmt");
  await expect(history.getByRole("row").filter({ hasText: "Customer" })).toContainText("Northwind Finance Limited");
});

test("a stale version gets the conflict message, the lost value and the reloaded record", async ({ page }) => {
  await open(page, KESTREL, "KFM-2026-1187");
  // Someone else saves first (the mock API lives in this page, so a fetch from here changes its record).
  const status = await page.evaluate(() => fetch("/api/v1/invoices/inv-nw-4", {
    method: "PATCH", headers: { "Content-Type": "application/json", "If-Match": "2" }, body: JSON.stringify({ fields: { customer_name: "Someone Else Ltd" } }),
  }).then((r) => r.status));
  expect(status).toBe(200);

  await field(page, "Supplier").fill("Kestrel FM");
  await field(page, "Supplier").press("Enter");
  const alert = page.getByRole("main").getByRole("alert");
  await expect(alert).toContainText("Someone else changed this invoice while you were editing. It has been reloaded with their changes.");
  await expect(alert).toContainText("Your change to supplier (Kestrel FM) was not saved.");
  await expect(field(page, "Customer")).toHaveValue("Someone Else Ltd");
  await expect(field(page, "Supplier")).toHaveValue("Kestrel Facilities Management");

  // Entering it again on the new version works.
  await field(page, "Supplier").fill("Kestrel FM");
  await field(page, "Supplier").press("Enter");
  await expect(page.getByRole("status")).toHaveText(/^Saved supplier at /);
  await expect(alert).toHaveCount(0);
});

test("approve with an open error goes to the error instead; reject asks why and sends If-Match", async ({ page }) => {
  const writes = ifMatches(page);
  await open(page, KESTREL, "KFM-2026-1187");
  await expect(page.getByText("1 error open")).toBeVisible();
  await field(page, "Supplier").focus();
  await page.getByRole("button", { name: /^Approve/ }).click();
  await expect(page.getByRole("status")).toHaveText("Fix the 1 open error before approving");
  await expect(field(page, "Line 4 amount")).toBeFocused();
  await page.getByRole("button", { name: /^Reject/ }).click();
  const dialog = page.getByRole("dialog", { name: "Reject this invoice" });
  await dialog.getByRole("radio", { name: "Unreadable" }).check();
  await dialog.getByRole("button", { name: "Reject" }).click();
  await expect(page.getByRole("status")).toHaveText("Rejected");
  await expect(page.locator("h1 + span").getByText("Rejected", { exact: true })).toBeVisible(); // the stamp
  await expect(page.getByText(/^Rejected by m\.okafor@northwind-finance\.example, .*\. Reason: Unreadable$/)).toBeVisible();
  await expect(page.getByRole("button", { name: /^Reject/ })).toBeDisabled();
  expect(writes).toEqual(["POST reject 2"]);
  // the decision is in History with its reason (contracts §9)
  await page.getByRole("button", { name: /History/ }).click();
  await expect(page.getByRole("dialog", { name: "History" }).getByRole("listitem").first()).toContainText("Rejected");
  await expect(page.getByRole("dialog", { name: "History" }).getByRole("listitem").first()).toContainText("Reason: Unreadable");
});

test("approve a clean invoice", async ({ page }) => {
  const writes = ifMatches(page);
  await open(page, "/invoices/inv-halden", "INV-88213");
  await expect(page.getByText("No open issues. Every check passed.")).toBeVisible();
  await page.getByRole("button", { name: /^Approve/ }).click();
  await expect(page.getByRole("status")).toHaveText("Approved");
  await expect(page.getByRole("button", { name: /^Approve/ })).toBeDisabled();
  expect(writes).toEqual(["POST approve 1"]);
});

test("approving with unsaved edits waits for them", async ({ page }) => {
  await open(page, "/invoices/inv-halden", "INV-88213");
  await expect(field(page, "Customer")).toHaveAttribute("readonly", ""); // auto-approved: locked until Edit
  await page.getByRole("button", { name: /^Edit/ }).click();
  await expect(page.getByText("Saving a change will return this invoice to review.")).toBeVisible();
  await field(page, "Customer").fill("Changed Ltd");
  await page.getByRole("button", { name: /^Approve/ }).click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveText("You have unsaved changes. Save them with Enter or discard them before you approve.");
});

test("Ctrl+Enter saves an edit on an already approved invoice", async ({ page }) => {
  const writes = ifMatches(page);
  await open(page, "/invoices/inv-halden", "INV-88213");
  await page.getByRole("button", { name: /^Approve/ }).click();
  await expect(page.getByRole("status")).toHaveText("Approved");
  await page.getByRole("button", { name: /^Edit/ }).click();
  await field(page, "Customer").fill("Changed Ltd");
  await page.keyboard.press("Control+Enter");
  await expect(page.getByRole("status").filter({ hasText: /^Saved customer/ })).toBeVisible();
  expect(writes).toEqual(["POST approve 1", expect.stringMatching(/^PATCH inv-halden /)]);
});

test("keyboard: Escape leaves the field, pages and the page outside the document, history, A/R never fire while typing", async ({ page }) => {
  const writes = ifMatches(page);
  await open(page, KESTREL, "KFM-2026-1187");
  await expect(field(page, "Line 4 amount")).toBeFocused(); // focus on open
  await page.keyboard.press("]"); // typed into the field, not a page turn
  await expect(field(page, "Line 4 amount")).toHaveValue("240.00]");
  await page.keyboard.press("Escape"); // undoes the draft
  await expect(field(page, "Line 4 amount")).toHaveValue("240.00");
  await page.keyboard.press("Escape"); // leaves the field: single keys work again
  await expect(field(page, "Line 4 amount")).not.toBeFocused();

  await expect(page.getByText("Page 1 of 3", { exact: true })).toBeVisible();
  await page.keyboard.press("]");
  await expect(page.getByText("Page 2 of 3", { exact: true })).toBeVisible();
  await page.keyboard.press("]");
  await page.keyboard.press("]"); // the page after the document, for context (Fable M5)
  await expect(page.getByText("File page 7, outside this document")).toBeVisible();
  await page.keyboard.press("[");
  await expect(page.getByText("Page 3 of 3", { exact: true })).toBeVisible();

  await page.keyboard.press("h");
  const history = page.getByRole("dialog", { name: "History" });
  await expect(history).toBeVisible();
  await expect(history.getByRole("heading", { name: "Extraction runs" })).toBeVisible();
  await page.keyboard.press("r"); // a dialog is open: no reject
  await page.keyboard.press("Escape");
  await expect(history).toBeHidden();

  const supplier = field(page, "Supplier");
  await supplier.click();
  await supplier.press("End");
  await page.keyboard.type(" ar"); // typing a and r in a field is text, not approve and reject
  await expect(supplier).toHaveValue("Kestrel Facilities Management ar");
  await supplier.press("Escape");
  await expect(supplier).toHaveValue("Kestrel Facilities Management");

  await supplier.press("Escape");
  await page.keyboard.press("r");
  await expect(page.getByRole("dialog", { name: "Reject this invoice" })).toBeVisible();
  await page.keyboard.press("Escape");
  expect(writes).toEqual([]);
});

test("a spreadsheet invoice shows its source cells instead of a page", async ({ page }) => {
  await open(page, "/invoices/inv-sheet", "FJ-0932");
  await expect(page.getByText("No page image: values were read from cells")).toBeVisible();
  await field(page, "Total").focus();
  await expect(page.getByText("Total comes from Invoices!G7")).toBeVisible();
});

test("a viewer sees values but no edit, approve or reject", async ({ page }) => {
  await mockBeforeLoad(page, (m) => {
    m.worker.use(m.http.get("/api/v1/auth/me", () => m.HttpResponse.json({ id: "u-2", email: "viewer@northwind-finance.example", role: "viewer" })));
  }, null);
  await open(page, KESTREL, "KFM-2026-1187");
  await expect(page.getByText("Viewer", { exact: true })).toBeVisible();
  await expect(field(page, "Supplier")).toHaveAttribute("readonly", "");
  await expect(page.getByRole("button", { name: /^Approve/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /^Reject/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /History/ })).toBeVisible();
});
