import { expect, test, type Page } from "@playwright/test";
import { open, recordDialogs } from "./helpers";

const LEAVE = "You have unsaved changes on this invoice. Leave and lose them?";
const supplier = (page: Page) => page.getByRole("textbox", { name: "Supplier", exact: true });

/** The Kestrel invoice, reached by clicking from its file so Back is an in-app history move. */
async function openInvoice(page: Page) {
  await open(page, "/files/f-northwind", "northwind-invoices-nov.pdf");
  await page.getByRole("region", { name: "Documents found" }).getByRole("link", { name: "KFM-2026-1187" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "KFM-2026-1187" })).toBeVisible();
}

async function draft(page: Page) {
  await supplier(page).fill("Kestrel draft");
  await expect(page.getByText("1 unsaved change.", { exact: false })).toBeVisible();
}

for (const dirty of [true, false]) {
  const when = dirty ? "with a draft, asks first" : "with no draft, does not ask";

  test(`nav link ${when}`, async ({ page }) => {
    const dialogs = recordDialogs(page, false);
    await openInvoice(page);
    if (dirty) {
      await draft(page);
      await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Search" }).click();
      await expect.poll(() => dialogs).toEqual([{ type: "confirm", message: LEAVE }]);
      await expect(page).toHaveURL(/\/invoices\/inv-nw-4$/);
      await expect(supplier(page)).toHaveValue("Kestrel draft");
      page.removeAllListeners("dialog");
      page.once("dialog", (d) => void d.accept());
    }
    await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Search" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Search" })).toBeVisible();
    if (!dirty) expect(dialogs).toEqual([]);
  });

  test(`sign out ${when}`, async ({ page }) => {
    const dialogs = recordDialogs(page, false);
    await openInvoice(page);
    if (dirty) {
      await draft(page);
      await page.getByRole("button", { name: "Sign out" }).click();
      await expect.poll(() => dialogs).toEqual([{ type: "confirm", message: LEAVE }]);
      await expect(page).toHaveURL(/\/invoices\/inv-nw-4$/);
      await expect(supplier(page)).toHaveValue("Kestrel draft");
    } else {
      await page.getByRole("button", { name: "Sign out" }).click();
      await expect(page).toHaveURL(/\/login$/);
      expect(dialogs).toEqual([]);
    }
  });

  test(`browser back ${when}`, async ({ page }) => {
    const dialogs = recordDialogs(page, false);
    await openInvoice(page);
    if (dirty) {
      await draft(page);
      await page.evaluate(() => history.back());
      await expect.poll(() => dialogs).toEqual([{ type: "confirm", message: LEAVE }]);
      await expect(page).toHaveURL(/\/invoices\/inv-nw-4$/);
      await expect(supplier(page)).toHaveValue("Kestrel draft");
    } else {
      await page.goBack();
      await expect(page.getByRole("heading", { level: 1, name: "northwind-invoices-nov.pdf" })).toBeVisible();
      expect(dialogs).toEqual([]);
    }
  });

  test(`closing the tab ${when}`, async ({ page }) => {
    const dialogs: string[] = [];
    page.on("dialog", (d) => { dialogs.push(d.type()); void d.accept(); });
    await openInvoice(page);
    if (dirty) await draft(page);
    else await supplier(page).click(); // the same user activation the browser needs before it may prompt
    await page.close({ runBeforeUnload: true });
    await expect.poll(() => page.isClosed()).toBe(true);
    expect(dialogs).toEqual(dirty ? ["beforeunload"] : []);
  });
}

test("a saved draft no longer asks", async ({ page }) => {
  const dialogs = recordDialogs(page, false);
  await openInvoice(page);
  await draft(page);
  await supplier(page).press("Enter");
  await expect(page.getByRole("status")).toHaveText(/^Saved supplier/);
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Files" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Files" })).toBeVisible();
  expect(dialogs).toEqual([]);
});

test("the skip link is not leaving: Back to the same page asks nothing, the next Back still asks", async ({ page }) => {
  const dialogs = recordDialogs(page, false);
  await openInvoice(page);
  await draft(page);
  await page.keyboard.press("Shift+Tab"); // out of the field and back to the page's start
  await page.evaluate(() => (document.querySelector('a[href="#main"]') as HTMLAnchorElement).focus());
  await page.keyboard.press("Enter"); // Skip to content: pushes #main
  await expect(page).toHaveURL(/#main$/);
  await expect(page.locator("main")).toBeFocused();
  await page.evaluate(() => history.back()); // back to the same invoice without the hash
  await expect(page).toHaveURL(/\/invoices\/inv-nw-4$/);
  await page.waitForTimeout(300);
  expect(dialogs).toEqual([]);
  await expect(supplier(page)).toHaveValue("Kestrel draft");
  await page.evaluate(() => history.back()); // now really leaving
  await expect.poll(() => dialogs).toEqual([{ type: "confirm", message: LEAVE }]);
  await expect(page).toHaveURL(/\/invoices\/inv-nw-4$/);
  await expect(supplier(page)).toHaveValue("Kestrel draft");
});

test("sign out with a draft, accepted: signs out, and the page load does not ask a second time", async ({ page }) => {
  const dialogs = recordDialogs(page, true);
  await openInvoice(page);
  await draft(page);
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/login$/);
  expect(dialogs).toEqual([{ type: "confirm", message: LEAVE }]); // no beforeunload after it
});
