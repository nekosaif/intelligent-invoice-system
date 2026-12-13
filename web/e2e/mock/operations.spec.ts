import { expect, test, type Page } from "@playwright/test";
import { mockNow, open } from "./helpers";

/** One of the key figures at the top: the value after its label. */
const figure = (page: Page, label: string) => page.getByRole("term").filter({ hasText: new RegExp(`^${label}$`) }).locator("xpath=following-sibling::dd[1]");
const row = (page: Page, table: string, label: string | RegExp) =>
  page.getByRole("region", { name: table }).getByRole("row", { name: label });

test("stats tables render, money strings exactly as sent", async ({ page }) => {
  await open(page, "/operations", "Operations");
  // cost_usd_per_document is "0.004210" on the wire: shown as is, never rounded through a float
  await expect(figure(page, "Cost per document")).toHaveText("US$0.004210");
  await expect(figure(page, "Straight-through")).toHaveText("61.8%");
  await expect(figure(page, "Went to review")).toHaveText("38.2%");
  await expect(figure(page, "Documents")).toHaveText("1,330");
  // contracts §9: the backlog leads and links to the queue; failures are named; corrections are a rate
  await expect(figure(page, "Waiting for review")).toHaveText(/^\d+$/);
  await page.getByRole("link", { name: "open the queue" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Review queue" })).toBeVisible();
  await page.goBack();
  await expect(row(page, "Why documents failed", "The model declined to read it").getByRole("cell")).toHaveText("9");
  await expect(row(page, "Corrections by field", "Total").getByRole("cell")).toHaveText(["41", "3.2%"]);

  await expect(row(page, "Documents by status", "Done").getByRole("cell")).toHaveText("1,284");
  await expect(row(page, "Documents by status", "All documents").getByRole("cell")).toHaveText("1,330");
  await expect(row(page, "Corrections by field", "Line item amount").getByRole("cell")).toHaveText(["16", "1.2%"]);

  const stages = page.getByRole("region", { name: "Time per stage" });
  await expect(stages.getByRole("columnheader", { name: "Typical (p50)" })).toBeVisible();
  await expect(stages.getByRole("row")).toHaveCount(12); // header + 11 stages
  await expect(stages.getByRole("rowheader").first()).toHaveText("Checking file");
  await expect(row(page, "Time per stage", "Reading pages").getByRole("cell")).toHaveCount(2);
});

test("a null cost reads as not recorded", async ({ page }) => {
  await open(page, "/operations", "Operations");
  await mockNow(page, (m) => {
    m.worker.use(m.http.get("/api/v1/stats", () => m.HttpResponse.json({
      straight_through_rate: 0, review_rate: 0, corrections_by_field: {}, stage_latency_ms: {}, cost_usd_per_document: null, documents_by_status: {},
    })));
  }, null);
  await page.getByRole("button", { name: "Refresh" }).click();
  await expect(figure(page, "Cost per document")).toHaveText("Not recorded");
  await expect(figure(page, "Straight-through")).toHaveText("No invoices yet");
  await expect(page.getByRole("term").filter({ hasText: "Waiting for review" })).toHaveCount(0); // an older server sends no backlog
  await expect(page.getByText("No finished stages yet.")).toBeVisible();
});
