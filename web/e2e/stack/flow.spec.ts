import { expect, request as pwRequest, test, type Page } from "@playwright/test";
import { randomBytes } from "node:crypto";
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { EMAIL, password, REPO, stackDown } from "./env";

// Task 27 (ruling R50c): the whole review workflow on the running stack, real pipeline and model.
// Log in, upload two synthetic invoices, wait for them, open one invoice, correct a field with the keyboard,
// approve it, find it through search, then upload a register spreadsheet listing both (one total changed on
// purpose), reconcile it against the invoice's file and see exactly one mismatch.
// Every upload is made unique (a random trailer), so the files are this run's own; they are deleted at the end
// with the admin eval user (DELETE /files is admin-only): EVAL_EMAIL / EVAL_PASSWORD or secrets/eval-password.

test.describe.configure({ mode: "serial" });
// Single-page samples whose real extraction (Qwen3.5-9B, uncalibrated) has no open error-severity issue on the
// first one, so it can be approved: 0011 (4 pages) is split 1 | 2-4 and loses its total; 0012 gets
// line_amount_mismatch errors. Measured 2026-12-13 on the dev stack.
const SAMPLES = (process.env.E2E_FLOW_SAMPLES ?? "0007,0012").split(",");
const RUN = randomBytes(4).toString("hex");
const DONE = new Set(["completed", "completed_with_errors", "failed", "rejected"]);
type Truth = { invoice_number: string; invoice_date: string; supplier_name: string; total: string; currency: string };
type Summary = { id: string; original_name: string; duplicate_of: string | null; status: string };

const dir = mkdtempSync(path.join(tmpdir(), "docintel-flow-"));
const truth = (s: string) => JSON.parse(readFileSync(path.join(REPO, "data/synth", s, "truth.json"), "utf8")) as Truth;
const [A, B] = SAMPLES.map(truth) as [Truth, Truth];
const names = { a: `flow-${RUN}-a.pdf`, b: `flow-${RUN}-b.pdf`, reg: `flow-${RUN}-register.csv` };
const ids: Record<string, string> = {};

function writeFiles(): string[] {
  // A trailer after %%EOF changes the SHA-256 (no duplicate_of an earlier upload) and nothing a reader sees.
  SAMPLES.forEach((s, i) => {
    const pdf = readFileSync(path.join(REPO, "data/synth", s, "clean.pdf"));
    writeFileSync(path.join(dir, i ? names.b : names.a), Buffer.concat([pdf, Buffer.from(`\n% e2e ${RUN}\n`)]));
  });
  const changed = (Number(A.total) + 100).toFixed(2); // the one deliberate mismatch
  const rows = [
    ["Invoice number", "Invoice date", "Supplier", "Total", "Currency"],
    [A.invoice_number, A.invoice_date, A.supplier_name, changed, A.currency],
    [B.invoice_number, B.invoice_date, B.supplier_name, B.total, B.currency],
  ];
  const csv = rows.map((r) => r.map((c) => `"${c.replaceAll('"', '""')}"`).join(",")).join("\r\n");
  writeFileSync(path.join(dir, names.reg), `${csv}\r\n`);
  return [names.a, names.b, names.reg].map((n) => path.join(dir, n));
}

async function uploadAndWait(page: Page, got: Summary[], paths: string[]) {
  const before = got.length;
  await page.goto("/files");
  await page.getByLabel("Choose files to upload").setInputFiles(paths);
  await expect.poll(() => got.length, { timeout: 60_000 }).toBe(before + paths.length);
  for (const s of got.slice(before)) {
    expect(s.duplicate_of, s.original_name).toBeNull();
    ids[s.original_name] = s.id;
  }
  for (const s of got.slice(before)) {
    await expect.poll(async () => {
      const f = (await (await page.request.get(`/api/v1/files/${s.id}`)).json()) as Summary;
      return DONE.has(f.status) ? f.status : "pending";
    }, { timeout: 420_000, intervals: [3_000] }).toMatch(/^completed/);
  }
}

async function signIn(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(EMAIL);
  await page.getByLabel("Password").fill(password());
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Files" })).toBeVisible();
}

test.beforeAll(async ({ request, baseURL }) => {
  const down = await stackDown(request, baseURL);
  test.skip(down !== null, down ?? "");
});

test.afterAll(async ({ baseURL }) => {
  const todo = Object.values(ids);
  if (!todo.length) return;
  const pwFile = path.join(REPO, "secrets/eval-password");
  const adminPw = process.env.EVAL_PASSWORD ?? (existsSync(pwFile) ? readFileSync(pwFile, "utf8").trim() : "");
  const admin = await pwRequest.newContext({ baseURL, ignoreHTTPSErrors: true, extraHTTPHeaders: { Origin: baseURL! } });
  const login = await admin.post("/api/v1/auth/login", { data: { email: process.env.EVAL_EMAIL ?? "eval@docintel.local", password: adminPw } });
  if (!login.ok()) throw new Error(`cleanup: admin login failed (${login.status()}); delete these files by hand: ${todo.join(", ")}`);
  for (const id of todo) {
    const r = await admin.delete(`/api/v1/files/${id}`);
    if (r.status() !== 204) throw new Error(`cleanup: DELETE /files/${id} answered ${r.status()}`);
  }
  await admin.dispose();
});

test("upload → extract → review → correct → approve → search → reconcile", async ({ page }) => {
  test.setTimeout(600_000);
  page.on("dialog", (d) => void d.accept()); // "Approve with N open warnings?"
  page.on("pageerror", (e) => console.log(`pageerror on ${page.url()}: ${e.stack ?? e.message}`)); // in the report output
  const pageErrors: string[] = [];
  page.on("pageerror", (e) => pageErrors.push(e.message));
  await signIn(page);

  // upload the two invoices through the upload zone, and wait for the real pipeline
  const got: Summary[] = [];
  page.on("response", async (r) => {
    if (r.url().endsWith("/api/v1/files") && r.request().method() === "POST" && r.status() === 202) got.push(...((await r.json()) as Summary[]));
  });
  const [pdfA, pdfB, register] = writeFiles();
  await uploadAndWait(page, got, [pdfA!, pdfB!]);

  // open invoice A from its file
  await page.goto(`/files/${ids[names.a]}`);
  await expect(page.getByRole("heading", { level: 1, name: names.a })).toBeVisible();
  await page.getByRole("link", { name: A.invoice_number }).first().click();
  await expect(page.getByRole("heading", { level: 1, name: A.invoice_number })).toBeVisible();

  // correct with the keyboard: every header field the real extraction left with an open error gets its printed
  // value (truth.json); otherwise the customer (not compared by reconciliation) gets a new name
  const invoiceId = /\/invoices\/([^/?#]+)/.exec(page.url())![1];
  const inv = (await (await page.request.get(`/api/v1/invoices/${invoiceId}`)).json()) as {
    issues: { code: string; severity: string; field: string | null; resolved_at: string | null }[];
  };
  const errors = inv.issues.filter((i) => i.severity === "error" && !i.resolved_at);
  test.info().annotations.push({ type: "open errors after extraction", description: JSON.stringify(errors.map((e) => `${e.code}:${e.field}`)) });
  const LABEL: Record<string, [string, keyof Truth]> = {
    invoice_number: ["Invoice number", "invoice_number"], invoice_date: ["Invoice date", "invoice_date"],
    supplier_name: ["Supplier", "supplier_name"], total: ["Total", "total"], currency: ["Currency", "currency"],
  };
  const fixes = [...new Set(errors.map((e) => e.field).filter((f): f is string => !!f && f in LABEL))];
  const unfixable = errors.filter((e) => !e.field || !(e.field in LABEL) || e.code === "duplicate_invoice");
  expect(unfixable, "open errors this flow cannot correct from truth.json (pick other E2E_FLOW_SAMPLES)").toEqual([]);
  const edit = page.getByRole("button", { name: /^Edit/ });
  if (await edit.count()) await edit.click(); // an auto-approved invoice is locked until Edit
  const corrections: [string, string][] = [];
  for (const f of fixes) {
    const [label, key] = LABEL[f]!;
    if ((await page.getByRole("textbox", { name: label, exact: true }).inputValue()) !== A[key]) corrections.push([label, A[key]]);
  }
  if (!corrections.length) corrections.push(["Customer", `E2E Customer ${RUN}`]);
  for (const [label, value] of corrections) {
    const box = page.getByRole("textbox", { name: label, exact: true });
    await box.focus();
    await page.keyboard.press("ControlOrMeta+A");
    await page.keyboard.type(value);
    await page.keyboard.press("Enter");
    await expect(page.getByRole("status")).toHaveText(/^Saved .* at /);
    await expect(box).toHaveAccessibleDescription(/Corrected by a person/);
  }

  // approve (warnings are confirmed by the dialog handler; an open error would block it)
  await page.getByRole("button", { name: /^Approve/ }).click();
  await expect(page.getByRole("status")).toHaveText(/^Approved/, { timeout: 15_000 });

  // find it through search
  await page.goto("/search");
  await page.getByRole("group", { name: "Search mode" }).getByRole("button", { name: "Keyword", exact: true }).click();
  await page.getByRole("searchbox", { name: "Search invoices" }).fill(A.invoice_number);
  await page.getByRole("button", { name: "Search", exact: true }).click();
  const results = page.getByRole("region", { name: "Results" });
  await expect(results.getByRole("link", { name: A.invoice_number, exact: true })).toBeVisible({ timeout: 30_000 });
  // UI milestone C1: a hit must render whole (issue counts, match reason), in every mode, without a page error;
  // real hits once lacked issue_counts and the page crashed on any hit
  const hit = results.getByRole("row").filter({ has: page.getByRole("link", { name: A.invoice_number, exact: true }) });
  await expect(hit).toContainText("Exact invoice number");
  await expect(hit.getByRole("cell").nth(5)).toHaveText(/^(None|\d+ (error|warning))/); // the Issues column, from issue_counts
  const [csv] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Download CSV" }).click()]);
  expect(csv.suggestedFilename()).toBe("search-results.csv");
  for (const mode of ["Hybrid", "Meaning", "Smart"] as const) {
    await page.getByRole("group", { name: "Search mode" }).getByRole("button", { name: mode, exact: true }).click();
    await page.getByRole("searchbox", { name: "Search invoices" }).fill(mode === "Smart" ? `invoices from ${A.supplier_name}` : A.supplier_name);
    await page.getByRole("button", { name: "Search", exact: true }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Search" })).toBeVisible();
    await expect(results.or(page.getByText("Nothing found.", { exact: false }))).toBeVisible({ timeout: 60_000 });
  }
  await page.reload(); // UI milestone I1: the page's own title on a hard load, not the app name
  await expect(page).toHaveTitle("Search – Docintel");
  expect(pageErrors, "uncaught errors in the page").toEqual([]);

  // the register is uploaded only now: each row becomes an invoice (spec: a register row is an invoice), and a
  // row with the same supplier and number flags a duplicate_invoice error, which would block approving A
  await uploadAndWait(page, got, [register!]);

  // reconcile the register against invoice A's file: exactly one mismatch (the changed total)
  await page.goto("/reconcile");
  await page.getByLabel("Left file").fill(names.reg);
  await page.getByLabel("Right file").fill(names.a);
  await page.getByRole("button", { name: "Compare" }).click();
  await expect(page.getByRole("heading", { level: 2, name: new RegExp(`^${names.reg} against ${names.a}`) })).toBeVisible({ timeout: 30_000 });
  const summary = page.getByRole("group", { name: "Summary, choose one to show only those" });
  await expect(summary.getByRole("button", { name: "1 differs" })).toBeVisible();
  await expect(page.getByRole("row", { name: /^Total / }).first()).toBeVisible();
  const id = new URL(page.url()).searchParams.get("id");
  const rec = (await (await page.request.get(`/api/v1/reconciliations/${id}`)).json()) as { summary: { mismatch: number } };
  expect(rec.summary.mismatch).toBe(1);
});
