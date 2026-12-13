import { expect, test, type Page } from "@playwright/test";
import { mockNow, open } from "./helpers";

const pdf = (name: string) => ({ name, mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.7\n%e2e\n") });
const chooser = (page: Page) => page.getByLabel("Choose files to upload");
const uploads = (page: Page) => page.getByRole("region", { name: "Upload files" }).getByRole("listitem");
const fileRow = (page: Page, name: string) => page.getByRole("row").filter({ has: page.getByRole("link", { name, exact: true }) });

test.beforeEach(async ({ page }) => { await open(page, "/files", "Files"); });

test("dropping several files shows each one's progress, then each reaches Completed", async ({ page }) => {
  // Hold the request a moment so the per-file progress bars can be seen, then let the mock answer.
  await mockNow(page, (m) => {
    m.worker.use(m.http.post("/api/v1/files", () => new Promise<undefined>((r) => setTimeout(r, 1500)), { once: true }));
  }, null);
  const names = ["e2e-drop-a.pdf", "e2e-drop-b.png", "e2e-drop-c.csv"];
  const dt = await page.evaluateHandle((names) => {
    const dt = new DataTransfer();
    for (const n of names) dt.items.add(new File([`e2e ${n}`], n));
    return dt;
  }, names);
  await page.getByText("Drop invoices here").dispatchEvent("drop", { dataTransfer: dt });

  for (const n of names) await expect(page.getByRole("progressbar", { name: `Uploading ${n}` })).toBeVisible();
  await expect(page.getByText(/^Uploading 3 of 3$/)).toBeVisible();
  for (const n of names) await expect(uploads(page).filter({ hasText: n })).toContainText("Accepted");
  await expect(page.getByText("3 accepted, 0 not accepted")).toBeVisible();

  // The mock moves each file one stage per ~1.5 s; the list polls every 2 s while anything is in flight.
  for (const n of names) {
    await expect(fileRow(page, n).getByText("Completed", { exact: true })).toBeVisible({ timeout: 45_000 });
  }
});

test("a file type the parser cannot read is refused before sending", async ({ page }) => {
  await chooser(page).setInputFiles([{ name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("hello") }, pdf("e2e-ok.pdf")]);
  const refused = uploads(page).filter({ hasText: "notes.txt" });
  await expect(refused).toContainText("Not sent");
  await expect(refused).toContainText("This file type is not supported.");
  await expect(uploads(page).filter({ hasText: "e2e-ok.pdf" })).toContainText("Accepted");
  await expect(page.getByText("1 accepted, 1 not accepted")).toBeVisible();
});

test("a part the server rejects after sniffing shows the reason", async ({ page }) => {
  await chooser(page).setInputFiles(pdf("e2e (locked).pdf"));
  const item = uploads(page).filter({ hasText: "e2e (locked).pdf" });
  await expect(item).toContainText("Rejected");
  await expect(item).toContainText("Password-protected PDF. Remove the password and upload again.");
});

test("413 from the server says the file is too large", async ({ page }) => {
  // A proxy's 413 has no JSON body, so the app must not rely on one.
  await mockNow(page, (m) => { m.worker.use(m.http.post("/api/v1/files", () => new m.HttpResponse(null, { status: 413 }))); }, null);
  await chooser(page).setInputFiles(pdf("e2e-big.pdf"));
  const item = uploads(page).filter({ hasText: "e2e-big.pdf" });
  await expect(item).toContainText("Not sent");
  await expect(item).toContainText("File is over the upload size limit. Split it into smaller files and upload them.");
});

test("429 from the server says to wait", async ({ page }) => {
  await mockNow(page, (m) => { m.worker.use(m.http.post("/api/v1/files", () => new m.HttpResponse(null, { status: 429 }))); }, null);
  await chooser(page).setInputFiles(pdf("e2e-busy.pdf"));
  const item = uploads(page).filter({ hasText: "e2e-busy.pdf" });
  await expect(item).toContainText("Not sent");
  await expect(item).toContainText("Too many attempts. Wait a minute and try again.");
});

test("a 429 with the API's JSON body reads the same", async ({ page }) => {
  await mockNow(page, (m) => { m.worker.use(m.http.post("/api/v1/files", () => m.HttpResponse.json({ code: "rate_limited" }, { status: 429 }))); }, null);
  await chooser(page).setInputFiles(pdf("e2e-busy2.pdf"));
  await expect(uploads(page).filter({ hasText: "e2e-busy2.pdf" })).toContainText("Too many attempts. Wait a minute and try again.");
});

test("finished notices stop at the latest 5; the rest collapse into one line with Dismiss all", async ({ page }) => {
  test.setTimeout(90_000); // the mock moves each file one stage per ~1.5 s
  // 7 uploads plus the mock's own queued files: more than 5 finish while the tab watches.
  await chooser(page).setInputFiles(Array.from({ length: 7 }, (_, i) => pdf(`e2e-pile-${i}.pdf`)));
  const notices = page.getByRole("status").filter({ hasText: / finished/ });
  const more = page.getByText(/^\d+ more finished\.$/);
  await expect(more).toBeVisible({ timeout: 60_000 });
  await expect(notices).toHaveCount(5);
  // the tab title counts every finished file, shown or collapsed
  await expect.poll(async () => `${await page.title()}|${5 + Number((await more.textContent())!.split(" ")[0])}`)
    .toMatch(/^\((\d+) finished\) .*\|\1$/);
  await page.getByRole("button", { name: "Dismiss all" }).click();
  await expect(notices).toHaveCount(0);
  await expect(more).toHaveCount(0);
  await expect.poll(() => page.title()).not.toMatch(/finished\)/);
});
