import { expect, test, type Page } from "@playwright/test";
import { EMAIL, password, stackDown, SYNTH_PDF } from "./env";

// Smoke against the real stack through Caddy. Only logs in and uploads one synthetic PDF (a rerun gets the
// earlier copy back as a duplicate); never deletes or edits anything.
test.describe.configure({ mode: "serial" });
let fileId: string | undefined;

test.beforeAll(async ({ request, baseURL }) => {
  const down = await stackDown(request, baseURL);
  test.skip(down !== null, down ?? "");
});

async function signIn(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(EMAIL);
  await page.getByLabel("Password").fill(password());
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Files" })).toBeVisible();
}

test("pages carry a per-request nonce CSP that the app's scripts satisfy; sign-in works", async ({ page }) => {
  const blocked: string[] = [];
  page.on("console", (m) => { if (/Content Security Policy/i.test(m.text())) blocked.push(m.text()); });
  const nonceOf = (csp: string | undefined) => /script-src 'self' 'nonce-([A-Za-z0-9+/=]+)' 'strict-dynamic'/.exec(csp ?? "")?.[1];

  const first = await page.goto("/login");
  const csp = first!.headers()["content-security-policy"];
  expect(csp).toContain("default-src 'self'");
  expect(csp).toContain("object-src 'none'");
  expect(csp).toContain("frame-ancestors 'none'");
  const nonce = nonceOf(csp);
  expect(nonce).toBeTruthy();
  const again = await page.goto("/login");
  expect(nonceOf(again!.headers()["content-security-policy"])).not.toBe(nonce);
  expect(await page.locator("script[nonce]").count()).toBeGreaterThan(0);

  await signIn(page); // the hydrated app runs under the policy, or this would not work
  expect(blocked).toEqual([]);
});

test("a synthetic invoice PDF uploads and reaches Completed", async ({ page }) => {
  test.setTimeout(170_000);
  await signIn(page);
  const sent = page.waitForResponse((r) => r.url().endsWith("/api/v1/files") && r.request().method() === "POST");
  await page.getByLabel("Choose files to upload").setInputFiles(SYNTH_PDF);
  const res = await sent;
  expect(res.status()).toBe(202);
  const [summary] = (await res.json()) as { id: string; duplicate_of: string | null }[];
  fileId = summary!.id;
  await expect(page.getByRole("region", { name: "Upload files" }).getByRole("listitem").filter({ hasText: "clean.pdf" }).first()).toContainText("Accepted");

  await page.goto(`/files/${fileId}`);
  await expect(page.getByRole("heading", { level: 1, name: "clean.pdf" })).toBeVisible();
  await expect(page.getByRole("main").getByText("Completed", { exact: true }).first()).toBeVisible({ timeout: 150_000 });
  await expect(page.getByText(/^PDF, 1 page, /)).toBeVisible();
});

test("the invoice found in it shows the extracted fields", async ({ page }) => {
  test.skip(!fileId, "the upload test did not run");
  await signIn(page);
  await page.goto(`/files/${fileId}`);
  await expect(page.getByRole("heading", { level: 1, name: "clean.pdf" })).toBeVisible();
  // UI round 2: the document's invoice link is named by its invoice number (data/synth/0000/truth.json)
  await page.getByRole("link", { name: "FA-2025-0001", exact: true }).click();
  await expect(page.getByRole("textbox", { name: "Invoice number", exact: true })).toHaveValue("FA-2025-0001");
  await expect(page.getByRole("textbox", { name: "Supplier", exact: true })).toHaveValue("Nielsen, Villa and May");
  await expect(page.getByRole("textbox", { name: "Total", exact: true })).toHaveValue("8371.03");
  await expect(page.getByRole("textbox", { name: "Currency", exact: true })).toHaveValue("USD");
});
