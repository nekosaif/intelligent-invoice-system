import { expect, test, type Page } from "@playwright/test";
import { mockBeforeLoad, open } from "./helpers";

const LEFT = "northwind-invoices-nov.pdf";
const RIGHT = "supplier-register-2026.xlsx";
const summary = (page: Page) => page.getByRole("group", { name: "Summary, choose one to show only those" });

async function compare(page: Page) {
  await page.getByLabel("Left file").fill(LEFT); // type-to-filter pickers (a text field with suggestions)
  await page.getByLabel("Right file").fill(RIGHT);
  await page.getByRole("button", { name: "Compare" }).click();
  await expect(page.getByRole("heading", { level: 2, name: new RegExp(`^${LEFT} against ${RIGHT}`) })).toBeVisible();
}

test("pick two files: outcome counts, value differences side by side, filter by outcome", async ({ page }) => {
  await open(page, "/reconcile", "Reconcile");
  await compare(page);
  const s = summary(page);
  // the refused page 3 has an empty invoice (contracts §9), so it is a second invoice only in the PDFs
  await expect(s.getByRole("button", { name: "6 in all" })).toHaveAttribute("aria-pressed", "true");
  await expect(s.getByRole("button", { name: "1 differs" })).toBeVisible();
  await expect(s.getByRole("button", { name: `2 only in ${LEFT}` })).toBeVisible();
  await expect(s.getByRole("button", { name: `2 only in ${RIGHT}` })).toBeVisible();
  await expect(s.getByRole("button", { name: "1 match" })).toBeVisible();
  await expect(page).toHaveURL(/\?id=rec-/);

  // BOS-20417 differs in tax, total and date: one row each, left value then right value
  const tax = page.getByRole("row", { name: /^Tax / });
  // money differences are right-aligned with the gap after the right value, computed exactly
  await expect(tax.getByRole("cell")).toHaveText(["193.28", "229.28+36.00"]);
  await expect(page.getByRole("row", { name: /^Total / }).getByRole("cell")).toHaveText(["1,159.68", "1,195.68+36.00"]);
  await expect(page.getByRole("rowheader", { name: "Invoice date" })).toBeVisible();
  await expect(page.getByText(`This invoice number appears more than once in ${RIGHT}.`, { exact: false })).toBeVisible();

  await s.getByRole("button", { name: "1 differs" }).click();
  await expect(page.getByRole("rowgroup").filter({ hasText: "Differs" })).toHaveCount(1);
  await expect(page.getByRole("link", { name: "BOS-20417" })).toHaveCount(2);
  await expect(page.getByRole("link", { name: "FJ-0932" })).toHaveCount(0);
});

test("the same file on both sides is refused", async ({ page }) => {
  await open(page, "/reconcile", "Reconcile");
  await page.getByLabel("Left file").fill(LEFT);
  await page.getByLabel("Right file").fill(LEFT);
  await expect(page.getByText("Choose two different files.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Compare" })).toBeDisabled();
});

test("a viewer sees the read-only sentence and no compare form", async ({ page }) => {
  await mockBeforeLoad(page, (m) => {
    m.worker.use(m.http.get("/api/v1/auth/me", () => m.HttpResponse.json({ id: "u-2", email: "viewer@northwind-finance.example", role: "viewer" })));
  }, null);
  await open(page, "/reconcile", "Reconcile");
  await expect(page.getByText("Starting a comparison needs reviewer access. You can open a comparison someone sends you a link to.")).toBeVisible();
  await expect(page.getByLabel("Left file")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Compare" })).toHaveCount(0);
});

test("a viewer's file list has no upload or reprocess", async ({ page }) => {
  await mockBeforeLoad(page, (m) => {
    m.worker.use(m.http.get("/api/v1/auth/me", () => m.HttpResponse.json({ id: "u-2", email: "viewer@northwind-finance.example", role: "viewer" })));
  }, null);
  await open(page, "/files", "Files");
  await expect(page.getByRole("link", { name: "northwind-invoices-nov.pdf" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Upload files" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /^Reprocess/ })).toHaveCount(0);
});
