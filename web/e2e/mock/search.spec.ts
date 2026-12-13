import { expect, test, type Page } from "@playwright/test";
import { open } from "./helpers";

const results = (page: Page) => page.getByRole("region", { name: "Results" });
const hit = (page: Page, invoice: string) => results(page).getByRole("row").filter({ has: page.getByRole("link", { name: invoice, exact: true }) });
const filters = (page: Page) => page.getByRole("group", { name: "Filters" });

async function search(page: Page, mode: "Hybrid" | "Keyword" | "Meaning" | "Smart", q: string) {
  await page.getByRole("group", { name: "Search mode" }).getByRole("button", { name: mode, exact: true }).click();
  await page.getByRole("searchbox", { name: "Search invoices" }).fill(q);
  await page.getByRole("button", { name: "Search", exact: true }).click();
}

test.beforeEach(async ({ page }) => { await open(page, "/search", "Search"); });

test("keyword finds words and exact invoice numbers", async ({ page }) => {
  await search(page, "Keyword", "toner");
  await expect(results(page).getByText("1 candidate, best first")).toBeVisible();
  await expect(hit(page, "BOS-20417")).toContainText("Brightline Office Supply Ltd");
  await expect(hit(page, "BOS-20417")).toContainText("Has your words");
  await expect(hit(page, "BOS-20417")).toContainText("GBP 1,159.68");

  await search(page, "Keyword", "kfm 2026 1187");
  await expect(hit(page, "KFM-2026-1187").first()).toContainText("Exact invoice number");
  await expect(page).toHaveURL(/mode=keyword/);
});

test("meaning finds related words; hybrid marks hits that have both", async ({ page }) => {
  await search(page, "Meaning", "cleaning");
  await expect(hit(page, "KFM-2026-1187").first()).toContainText("Close in meaning");
  await expect(results(page).getByText("Has your words")).toHaveCount(0);

  await page.getByRole("group", { name: "Search mode" }).getByRole("button", { name: "Hybrid" }).click();
  await expect(page.getByRole("group", { name: "Search mode" }).getByRole("button", { name: "Hybrid" })).toHaveAttribute("aria-pressed", "true");
  await expect(hit(page, "KFM-2026-1187").first()).toContainText("Your words and close in meaning");
});

test("smart turns a sentence into chips that can be edited and removed", async ({ page }) => {
  // no month or "last quarter": the mock reads those against today's date
  await search(page, "Smart", "freight over 1000 in eur");
  await expect(page.getByText("Smart search read “freight over 1000 in eur” as a search for “freight” with the filters above. Change or remove any of them.")).toBeVisible();
  const chips = filters(page);
  await expect(chips.getByRole("button", { name: "Minimum total: 1,000.00" })).toBeVisible();
  await expect(chips.getByRole("button", { name: "Currency: EUR" })).toBeVisible();
  await expect(hit(page, "INV-88213")).toContainText("Halden Freight AS");

  // edit: raise the minimum above every invoice
  await chips.getByRole("button", { name: "Minimum total: 1,000.00" }).click();
  await chips.getByRole("textbox", { name: "Minimum total" }).fill("abc");
  await expect(chips.getByRole("button", { name: "Apply" })).toBeDisabled();
  await chips.getByRole("textbox", { name: "Minimum total" }).fill("5000");
  await chips.getByRole("button", { name: "Apply" }).click();
  await expect(chips.getByRole("button", { name: "Minimum total: 5,000.00" })).toBeVisible();
  await expect(page.getByText("Nothing found. Try fewer words, another mode, or remove a filter.")).toBeVisible();

  // remove: the hit comes back, and no new parse brings the chip back
  await chips.getByRole("button", { name: "Remove minimum total" }).click();
  await expect(chips.getByRole("button", { name: /^Minimum total/ })).toHaveCount(0);
  await expect(hit(page, "INV-88213")).toBeVisible();
});

test("smart search over the rate limit says so and falls back", async ({ page }) => {
  // The mock allows 3 smart parses a minute (src/mocks/search.ts).
  for (const q of ["freight in november", "toner in november", "cleaning in november"]) {
    await search(page, "Smart", q);
    await expect(page.getByText(`Smart search read “${q}”`, { exact: false })).toBeVisible();
  }
  await search(page, "Smart", "print in november");
  await expect(page.getByText("Smart search is rate-limited right now, so these are normal search results for your words. Try smart search again in a minute.")).toBeVisible();
});

test("filters alone list hits that fit them", async ({ page }) => {
  await page.getByRole("combobox", { name: "Filter to add" }).selectOption("supplier");
  await page.getByRole("button", { name: "Add filter" }).click();
  await filters(page).getByRole("textbox", { name: "Supplier" }).fill("Halden");
  await filters(page).getByRole("button", { name: "Apply" }).click();
  await expect(filters(page).getByRole("button", { name: "Supplier: Halden" })).toBeVisible();
  await expect(results(page).getByText("2 candidates, newest first")).toBeVisible();
  await expect(hit(page, "INV-88213")).toContainText("Fits the filters");
  await expect(hit(page, "CN-2291")).toContainText("EUR -300.00");
  await expect(hit(page, "CN-2291")).toContainText("Fits the filters");
});

test("pagination moves through the candidates 20 at a time", async ({ page }) => {
  // Currency GBP alone: the 2026 invoices plus the 26 rows of supplier-register-2025.xlsx, newest first.
  await page.getByRole("combobox", { name: "Filter to add" }).selectOption("currency");
  await page.getByRole("button", { name: "Add filter" }).click();
  await filters(page).getByRole("textbox", { name: "Currency" }).fill("gbp");
  await filters(page).getByRole("button", { name: "Apply" }).click();
  await expect(filters(page).getByRole("button", { name: "Currency: GBP" })).toBeVisible();

  const count = page.getByText(/^\d+–\d+ of \d+ candidates, newest first$/);
  await expect(count).toHaveText(/^1–20 of (\d+) candidates/);
  const total = Number(/of (\d+)/.exec((await count.textContent())!)![1]);
  expect(total).toBeGreaterThan(20);
  expect(total).toBeLessThanOrEqual(40);
  const rows = results(page).getByRole("row");
  await expect(rows).toHaveCount(21); // header + 20
  const firstPage = await rows.nth(1).getByRole("link").textContent();

  const pages = page.getByRole("navigation", { name: "Pages" });
  await expect(pages.getByRole("button", { name: "Previous" })).toBeDisabled();
  await pages.getByRole("button", { name: "Next" }).click();
  await expect(count).toHaveText(`21–${total} of ${total} candidates, newest first`);
  await expect(rows).toHaveCount(total - 20 + 1);
  await expect(page).toHaveURL(/offset=20/);
  await expect(pages.getByRole("button", { name: "Next" })).toBeDisabled();
  await expect(rows.nth(1).getByRole("link")).not.toHaveText(firstPage!);
  await expect(results(page).getByText("Fits the filters").first()).toBeVisible();

  await pages.getByRole("button", { name: "Previous" }).click();
  await expect(count).toHaveText(`1–20 of ${total} candidates, newest first`);
  await expect(rows.nth(1).getByRole("link")).toHaveText(firstPage!);
  await expect(page).not.toHaveURL(/offset=/);
});

test("/ focuses the search box", async ({ page }) => {
  await page.keyboard.press("/");
  await expect(page.getByRole("searchbox", { name: "Search invoices" })).toBeFocused();
});
