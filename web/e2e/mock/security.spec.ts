import { expect, test } from "@playwright/test";
import { open, recordDialogs } from "./helpers";

// The CSP header with a nonce is production only (src/proxy.ts), so it is checked in the stack project (e2e/stack).

const XSS = "<img src=x onerror=alert(1)>";

test("a file named like markup is shown as text and runs nothing", async ({ page }) => {
  const dialogs = recordDialogs(page);
  await open(page, "/files", "Files");
  await page.getByLabel("Choose files to upload").setInputFiles({ name: `${XSS}.pdf`, mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.7\n") });
  await expect(page.getByRole("region", { name: "Upload files" }).getByText(`${XSS}.pdf`, { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: `${XSS}.pdf`, exact: true })).toBeVisible();
  await page.getByRole("link", { name: `${XSS}.pdf`, exact: true }).click();
  await expect(page.getByRole("heading", { level: 1, name: `${XSS}.pdf` })).toBeVisible();
  await expect(page.locator('img[src="x"]')).toHaveCount(0);
  expect(dialogs).toEqual([]);
});

test("a supplier name like markup is stored, searched and shown as text", async ({ page }) => {
  const dialogs = recordDialogs(page);
  await open(page, "/invoices/inv-halden", "INV-88213");
  await page.getByRole("button", { name: /^Edit/ }).click(); // an auto-approved invoice is locked until Edit
  const supplier = page.getByRole("textbox", { name: "Supplier", exact: true });
  await supplier.fill(XSS);
  await supplier.press("Enter");
  await expect(page.getByRole("status").filter({ hasText: /^Saved supplier/ })).toBeVisible();
  await expect(page.getByText(`${XSS}, EUR 2,300.00, Invoice, page 1 of the file`)).toBeVisible();

  // client-side navigation keeps the in-page mock's edited record
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Search" }).click();
  await page.getByRole("searchbox", { name: "Search invoices" }).fill("INV-88213");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  const hit = page.getByRole("region", { name: "Results" }).getByRole("row").filter({ hasText: "INV-88213" });
  await expect(hit.getByRole("cell", { name: XSS, exact: true })).toBeVisible();
  await expect(page.locator('img[src="x"]')).toHaveCount(0);
  expect(dialogs).toEqual([]);
});
