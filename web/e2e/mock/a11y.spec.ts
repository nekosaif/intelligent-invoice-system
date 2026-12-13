import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Locator, type Page } from "@playwright/test";
import { open } from "./helpers";

async function seriousViolations(page: Page) {
  // nextjs-portal is the dev server's own overlay; it is not in the production build.
  const { violations, passes } = await new AxeBuilder({ page }).exclude("nextjs-portal").analyze();
  expect(passes.length).toBeGreaterThan(0); // the scan really ran on the page
  return violations.filter((v) => v.impact === "serious" || v.impact === "critical")
    .map((v) => `${v.id} (${v.impact}): ${v.help} at ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
}

// [name, path, h1, something that only shows once the screen's data has loaded]
const SCREENS: [string, string, RegExp | string, (p: Page) => Locator][] = [
  ["sign-in", "/login", "Sign in", (p) => p.getByRole("button", { name: "Sign in" })],
  ["file list", "/files", "Files", (p) => p.getByRole("link", { name: "northwind-invoices-nov.pdf" })],
  ["file detail", "/files/f-northwind", "northwind-invoices-nov.pdf", (p) => p.getByRole("list", { name: "Stages" })],
  ["spreadsheet file", "/files/f-register", "supplier-register-2026.xlsx", (p) => p.getByRole("cell", { name: "FJ-0932" })],
  ["review screen", "/invoices/inv-nw-4", "KFM-2026-1187", (p) => p.getByRole("img", { name: /^Page 1 of 3/ })],
  ["review, no invoice number", "/invoices/inv-nw-7", "No invoice number", (p) => p.getByRole("img", { name: /^Page 1 of 3/ })],
  ["review, spreadsheet row", "/invoices/inv-sheet", "FJ-0932", (p) => p.getByText("No page image: values were read from cells")],
  ["search", "/search", "Search", (p) => p.getByRole("searchbox", { name: "Search invoices" })],
  ["reconcile", "/reconcile", "Reconcile", (p) => p.locator("datalist option[value='northwind-invoices-nov.pdf']").first()],
  ["review queue", "/review", "Review queue", (p) => p.getByRole("link", { name: "KFM-2026-1187" })],
  ["review, refused document", "/invoices/inv-nw-3", "No invoice number", (p) => p.getByText("The model declined to read this document", { exact: false })],
  ["operations", "/operations", "Operations", (p) => p.getByText("US$0.004210")],
];

for (const [name, path, heading, ready] of SCREENS) {
  test(`${name} has no serious or critical axe violations`, async ({ page }) => {
    await open(page, path, heading);
    await expect(ready(page)).toBeAttached();
    await page.waitForLoadState("load");
    expect(await seriousViolations(page)).toEqual([]);
  });
}

test("states behind interaction: focused evidence, history drawer, search results, comparison", async ({ page }) => {
  await open(page, "/invoices/inv-nw-4", "KFM-2026-1187");
  await page.getByRole("textbox", { name: "Supplier", exact: true }).fill("Kestrel draft");
  await expect(page.getByText("Supplier, highlighted below")).toBeVisible();
  expect(await seriousViolations(page)).toEqual([]);
  await page.getByRole("button", { name: /History/ }).click();
  await expect(page.getByRole("dialog", { name: "History" }).getByRole("heading", { name: "Extraction runs" })).toBeVisible();
  expect(await seriousViolations(page)).toEqual([]);

  await open(page, "/search?q=cleaning&mode=hybrid&supplier=Kestrel", "Search");
  await expect(page.getByRole("region", { name: "Results" })).toBeVisible();
  expect(await seriousViolations(page)).toEqual([]);

  await open(page, "/reconcile", "Reconcile");
  await page.getByLabel("Left file").fill("northwind-invoices-nov.pdf");
  await page.getByLabel("Right file").fill("supplier-register-2026.xlsx");
  await page.getByRole("button", { name: "Compare" }).click();
  await expect(page.getByRole("group", { name: /^Summary/ })).toBeVisible();
  expect(await seriousViolations(page)).toEqual([]);
});
