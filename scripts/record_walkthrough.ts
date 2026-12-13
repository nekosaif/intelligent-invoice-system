// Records the walkthrough video (docs/walkthrough-script.md) on the running stack, with on-screen captions
// instead of a narrator. Needs the stack up (https://localhost:8443) and a fresh `make demo` set.
//
//   cd web && node ../scripts/record_walkthrough.ts            # writes a .webm into $WALKTHROUGH_OUT (default /tmp)
//   ffmpeg -i <webm> -c:v libx264 -crf 28 -preset slow -pix_fmt yuv420p -movflags +faststart -an docs/walkthrough/walkthrough.mp4
//   make demo-clean                                            # it approves and corrects demo invoices
//
// The demo password is read from secrets/demo-password and only ever typed into the masked password field.
// DWELL scales every caption pause (0.1 for a quick rehearsal). It runs with Node's type stripping, so the
// TypeScript here is annotations only; Playwright is loaded from web/node_modules.
import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import type { Locator } from "@playwright/test";

const ROOT = path.resolve(import.meta.dirname, "..");
const require = createRequire(path.join(ROOT, "web/package.json"));
const { chromium, expect } = require("@playwright/test") as typeof import("@playwright/test");

const BASE = process.env.BASE_URL ?? "https://localhost:8443";
const OUT = process.env.WALKTHROUGH_OUT ?? "/tmp/docintel-walkthrough";
const DWELL = Number(process.env.DWELL ?? 1);
const SEED = process.env.DEMO_SEED ?? "2026";
const LIVE = path.join(ROOT, "data/demo", SEED, "upload-live.pdf");

const done: string[] = [];
const failed: string[] = [];
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms * DWELL));

mkdirSync(OUT, { recursive: true });
const browser = await chromium.launch({ slowMo: 120 });
const ctx = await browser.newContext({
  baseURL: BASE, ignoreHTTPSErrors: true, locale: "en-GB", timezoneId: "Europe/London",
  viewport: { width: 1440, height: 900 }, recordVideo: { dir: OUT, size: { width: 1440, height: 900 } },
});
const page = await ctx.newPage();
let lastDialog = "";
page.on("dialog", (d) => { lastDialog = d.message().split("\n")[0]!.trim(); void d.accept(); }); // "Approve with N open warnings?"

// The caption bar survives full page loads through sessionStorage. Styles are set through el.style (CSP).
await page.addInitScript(() => {
  const show = () => {
    let text: string | null = null;
    try { text = sessionStorage.getItem("wt-caption"); } catch { return; }
    if (!text || document.getElementById("wt-caption")) return;
    (window as unknown as { wtCaption: (t: string) => void }).wtCaption?.(text);
  };
  (window as unknown as { wtCaption: (t: string) => void }).wtCaption = (t: string) => {
    let el = document.getElementById("wt-caption");
    if (!el) {
      el = document.createElement("div");
      el.id = "wt-caption";
      el.setAttribute("aria-hidden", "true");
      Object.assign(el.style, {
        position: "fixed", left: "50%", bottom: "18px", transform: "translateX(-50%)", zIndex: "2147483647",
        maxWidth: "1040px", width: "max-content", padding: "12px 20px", borderRadius: "8px", pointerEvents: "none",
        background: "rgba(17, 24, 39, 0.92)", color: "#fff", font: "500 19px/1.45 system-ui, sans-serif",
        boxShadow: "0 4px 18px rgba(0,0,0,.25)", textAlign: "center",
      });
      document.documentElement.appendChild(el);
    }
    // a modal <dialog> sits in the top layer, above any z-index: the caption goes inside the open one
    const host = document.querySelector("dialog[open]") ?? document.documentElement;
    if (el.parentElement !== host) host.appendChild(el);
    el.textContent = t;
    try { sessionStorage.setItem("wt-caption", t); } catch { /* about:blank has no storage */ }
  };
  window.addEventListener("load", () => setTimeout(show, 300));
});

/** Shows a caption and waits long enough to read it (about 4 words a second, 2.5 to 6 s). */
async function cap(text: string, extraMs = 0) {
  await page.evaluate((t) => (window as unknown as { wtCaption: (t: string) => void }).wtCaption(t), text);
  await sleep(Math.min(6000, Math.max(2500, text.split(/\s+/).length * 250)) + extraMs);
}

/** Outlines an element for a moment, the stand-in for a pointer (the video has no cursor). */
async function point(loc: Locator, ms = 2500) {
  await loc.scrollIntoViewIfNeeded();
  await loc.evaluate((el: HTMLElement) => { el.style.outline = "3px solid #f59e0b"; el.style.outlineOffset = "3px"; });
  await sleep(ms);
  await loc.evaluate((el: HTMLElement) => { el.style.outline = ""; el.style.outlineOffset = ""; }).catch(() => {});
}

async function step(name: string, fn: () => Promise<void>) {
  console.log(`step: ${name}`);
  try { await fn(); done.push(name); } catch (e) { failed.push(`${name}: ${(e as Error).message.split("\n")[0]}`); console.log(`  FAILED ${e}`); }
}

const h1 = (name: string | RegExp) => page.getByRole("heading", { level: 1, name });
const nav = (name: string | RegExp) => page.getByRole("navigation", { name: "Main" }).getByRole("link", { name });
const fileRow = (name: string) => page.getByRole("row").filter({ has: page.getByRole("link", { name, exact: true }) });

/** Shows a local text file in the same page (video is per page): markdown rendered, anything else as is. */
async function showFile(rel: string) {
  const src = readFileSync(path.join(ROOT, rel), "utf8");
  const body = rel.endsWith(".md")
    ? execFileSync("python3", ["-I", "-c", "import sys,markdown;print(markdown.markdown(sys.stdin.read(),extensions=['tables','fenced_code']))"], { input: src }).toString()
    : `<pre>${src.replace(/&/g, "&amp;").replace(/</g, "&lt;")}</pre>`;
  await page.goto("about:blank");
  await page.setContent(`<!doctype html><meta charset="utf-8"><style>
    body{font:15px/1.55 system-ui,sans-serif;color:#1f2937;max-width:1180px;margin:0 auto;padding:24px 40px 140px}
    .path{font:600 13px ui-monospace,monospace;color:#6b7280;border-bottom:1px solid #e5e7eb;padding-bottom:8px}
    table{border-collapse:collapse;font-size:13px;margin:12px 0}td,th{border:1px solid #d1d5db;padding:4px 8px;vertical-align:top}
    th{background:#f3f4f6}pre{background:#f9fafb;border:1px solid #e5e7eb;padding:16px;font-size:15px;white-space:pre-wrap}
    code{font-size:13px}</style><div class="path">${rel}</div>${body}`);
}

async function scrollThrough(px: number, steps: number, pauseMs: number) {
  for (let i = 0; i < steps; i++) { await page.mouse.wheel(0, px); await sleep(pauseMs); }
}

let liveId = "";
try {
  await step("sign in", async () => {
    await page.goto("/login");
    await cap("docintel, recorded on the live development stack: local Qwen3.5-9B model on one GPU. Signing in as the demo admin.");
    await page.getByLabel("Email").pressSequentially("demo@docintel.local", { delay: 40 });
    await page.getByLabel("Password").fill(readFileSync(path.join(ROOT, "secrets/demo-password"), "utf8").trim()); // masked
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(h1("Files")).toBeVisible();
  });

  await step("1 what this is", async () => {
    await cap("docintel turns invoices, receipts, scans and spreadsheets into invoice records. A language model reads them, but is not trusted.");
    await cap("Every value must point at the printed line it came from, and code checks that. Anything doubtful goes to a person.");
    await cap("The demo set: a digital invoice, a scanned receipt, a PDF with three invoices, a password-protected PDF and an accounting register.");
    await point(fileRow("three-invoices.pdf").getByRole("cell").first(), 3000);
    await cap("Each file shows its status and pages, and how many invoices it held and how many still wait for review.");
  });

  await step("2 upload and progress", async () => {
    await cap("Next, a new invoice dropped onto the upload zone: upload-live.pdf, a sixth demo file.");
    const posted = page.waitForResponse((r) => r.url().endsWith("/api/v1/files") && r.request().method() === "POST");
    const dt = await page.evaluateHandle((b64: string) => {
      const dt = new DataTransfer();
      dt.items.add(new File([Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))], "upload-live.pdf", { type: "application/pdf" }));
      return dt;
    }, readFileSync(LIVE).toString("base64"));
    const zone = page.getByRole("region", { name: "Upload files" }).locator("> div").first(); // the drop handler
    await zone.dispatchEvent("dragover", { dataTransfer: dt });
    await sleep(1200);
    await zone.dispatchEvent("drop", { dataTransfer: dt });
    liveId = ((await (await posted).json()) as { id: string }[])[0]!.id;
    await cap("Uploads stream into encrypted storage, one key per file. A sandbox with no network and no secrets checks the real type and renders the pages.");
    await page.getByRole("link", { name: "upload-live.pdf" }).first().click();
    await expect(h1("upload-live.pdf")).toBeVisible();
    await cap("The stage timeline fills in as the worker goes: Checking file, Reading pages, Finding documents, Extracting, Checking, Indexing.");
    await cap("Each stage is a durable step: if the worker is killed halfway, it resumes from the last finished step.");
    const stages = page.getByRole("list", { name: "Stages" });
    await expect(stages.getByRole("listitem").filter({ hasText: "Indexing" })).toContainText("Done", { timeout: 300_000 });
    await point(stages, 3000);
    const took = (await stages.getByRole("listitem").filter({ hasText: "Extracting" }).textContent())?.match(/Done\s*(\d[\d.]*\s*(?:ms|s|min(?:\s*\d+\s*s)?))/)?.[1]?.trim();
    await cap(`Done: each stage with its duration. The model's extraction is the slow part${took ? `, ${took} for this page on the local GPU` : ""}.`);
  });

  await step("3 rejected file", async () => {
    await nav("Files").click();
    await expect(h1("Files")).toBeVisible();
    await page.getByRole("group", { name: "Filter by status" }).getByRole("button", { name: "Rejected", exact: true }).click();
    await point(fileRow("locked.pdf"), 1500);
    await cap("locked.pdf was refused before anything read it: a password-protected PDF, with the reason in plain words.");
    await cap("Macro workbooks, zip bombs and oversized files are refused the same way, each with its reason.");
    await page.getByRole("group", { name: "Filter by status" }).getByRole("button", { name: "All", exact: true }).click();
  });

  await step("4 splitting a long PDF", async () => {
    await page.getByRole("link", { name: "three-invoices.pdf", exact: true }).click();
    await expect(h1("three-invoices.pdf")).toBeVisible();
    await point(page.getByRole("region", { name: "Documents found" }), 1500);
    await cap("One PDF, three invoices. Page counters and invoice numbers decide most boundaries; the model is asked only about unclear ones.");
    await cap("Here every split is flagged uncertain, so Fix page ranges lets a person check where each document starts and ends.");
    await page.getByRole("button", { name: "Fix page ranges" }).click();
    const dlg = page.getByRole("dialog", { name: "Fix page ranges" });
    await expect(dlg).toBeVisible();
    await cap("The filmstrip shows every page. Clicking a gap starts a new document, clicking a divider joins pages.");
    const next = dlg.getByRole("button", { name: "Next uncertain split" });
    if (await next.isVisible()) { await next.click(); await cap("Next uncertain split steps through the doubtful ones. Cancel, nothing saved."); }
    await dlg.getByRole("button", { name: "Cancel" }).click();
  });

  await step("5a review queue, approve and next", async () => {
    await nav(/^Review/).click();
    await expect(h1("Review queue")).toBeVisible();
    await point(page.getByText(/waiting, open problems first/), 1000);
    await cap("The review queue: open problems first, then oldest. It filters by file, supplier, date and problem, and downloads as CSV.");
    const start = page.getByRole("link", { name: "Start reviewing" });
    const before = await start.getAttribute("href");
    await page.getByLabel("File", { exact: true }).selectOption({ label: "three-invoices.pdf" });
    await expect(start).not.toHaveAttribute("href", before ?? "");
    await sleep(1000);
    await start.click();
    await expect(page.getByRole("button", { name: "Approve" })).toBeVisible();
    const first = (await page.getByRole("heading", { level: 1 }).textContent())?.trim() ?? "";
    await cap(`Reviewing three-invoices.pdf one by one: ${first}, 1 of 3. Its values match the page; the open warning is only the uncertain split.`);
    await page.getByRole("button", { name: "Approve" }).click();
    await expect(page.getByText(`Approved ${first}`)).toBeVisible();
    await cap(`The browser asked once, "${lastDialog.replace(/\s+/g, " ")}", and the approval went through.`);
    await cap(`The screen moved straight to the next invoice in the queue, now 1 of 2, with a note that ${first} was approved.`);
  });

  await step("5b evidence, null field, confirm, approve, history", async () => {
    await nav("Files").click();
    await page.getByRole("link", { name: "invoice-digital.pdf", exact: true }).click();
    await page.getByRole("link", { name: "INV-2026-0013" }).click();
    await expect(h1("INV-2026-0013")).toBeVisible();
    await cap("The page on the left, the values on the right. Focus starts on the first field with a problem, and its evidence is outlined on the page.");
    for (const f of ["Supplier", "Invoice number", "Total"]) {
      await page.getByRole("textbox", { name: f, exact: true }).focus();
      await cap(`${f}: the outline on the page moves to the line this value was read from.`, -500);
    }
    await page.getByRole("button", { name: "Show all fields" }).click();
    await cap("Show all fields outlines every value's evidence at once.");
    await page.getByRole("button", { name: "Zoom in" }).click();
    await sleep(900);
    await page.getByRole("button", { name: "Zoom in" }).click();
    await cap("Zoom in to check small print.", -500);
    await page.getByRole("button", { name: "Zoom out" }).click();
    await sleep(900);
    await page.getByRole("button", { name: /fit to width/ }).click();
    await sleep(900);

    const subtotal = page.getByRole("textbox", { name: "Subtotal", exact: true });
    await subtotal.focus();
    await point(subtotal, 1000);
    await cap("This invoice prints no subtotal. The model offered 12428.35 anyway: it added up the lines, but that number is printed nowhere on the page.");
    await point(page.getByRole("button", { name: "Use 12428.35" }), 1000);
    await cap("So the system refused to store it and kept the model's answer aside, with the reason. Empty is the right answer here; it stays empty.");

    const date = page.getByRole("textbox", { name: "Invoice date", exact: true });
    await date.focus();
    await cap("The invoice date reads 05/02/2026, which could be day first or month first. The page agrees with 5 February 2026.");
    await page.getByRole("button", { name: "Correct as read" }).click();
    await sleep(1500);
    await cap("Correct as read records that a person confirmed the value against the page.");

    await page.getByRole("button", { name: "Approve" }).click();
    await expect(page.getByText("Approved", { exact: true }).first()).toBeVisible();
    await cap(`Approve. The browser listed the open warnings once, "${lastDialog.replace(/\s+/g, " ")}", and the header now reads Approved, with who and when.`);
    await page.getByRole("button", { name: /History/ }).click();
    const hist = page.getByRole("dialog", { name: "History" });
    await expect(hist).toBeVisible();
    await cap("History: the decision, the confirmation of the date, and every extraction run.");
    await hist.getByRole("heading", { name: "Extraction runs" }).scrollIntoViewIfNeeded();
    await cap("Each run with its model, the hash of the prompt version, tokens, cost and time. Local models record no cost.");
    await page.keyboard.press("Escape");
  });

  await step("5c receipt, correct a value", async () => {
    await nav(/^Review/).click();
    await page.getByLabel("File", { exact: true }).selectOption({ label: "receipt-scan.png" });
    await page.getByRole("link", { name: "No invoice number" }).click();
    await expect(h1("No invoice number")).toBeVisible();
    await cap("A real shop receipt from the CORD dataset, read by OCR. Fields a receipt does not print, like an invoice number, are shown missing, not invented.");
    const qty = page.getByRole("textbox", { name: "Line 2 quantity" });
    await qty.scrollIntoViewIfNeeded();
    await point(qty, 1000);
    await cap("The receipt prints 1 EGG TART, but line 2's quantity came back empty. A reviewer corrects it.");
    await qty.click();
    await qty.pressSequentially("1", { delay: 200 });
    await page.keyboard.press("Enter");
    await sleep(1500);
    await cap("Enter saves it with the invoice's version, so two reviewers cannot overwrite each other silently. The other gaps are left for a person.");
  });

  await step("6 search", async () => {
    await nav("Search").click();
    await expect(h1("Search")).toBeVisible();
    const run = async (mode: string, q: string) => {
      await page.getByRole("group", { name: "Search mode" }).getByRole("button", { name: mode, exact: true }).click();
      const box = page.getByRole("searchbox", { name: "Search invoices" });
      await box.fill("");
      await box.pressSequentially(q, { delay: 60 });
      await page.getByRole("button", { name: "Search", exact: true }).click();
      await expect(page.getByText(/candidates?, (best|newest) first/)).toBeVisible({ timeout: 30_000 });
    };
    await run("Keyword", "Grégoire");
    await cap("Keyword search for a supplier: the PDF's invoice and the register's row both come back.");
    await run("Keyword", "B-2026-0002");
    await point(page.getByRole("columnheader", { name: "Match" }), 1000);
    await cap("An invoice number: the exact matches first, then near ones. The Match column says how each hit matched.");
    await run("Meaning", "lighting");
    await cap("Meaning search finds invoices about the same thing in other words: \"lighting\" ranks the invoice with LED lamps first.");
    await run("Smart", "invoices over 20000 this year");
    await expect(page.getByRole("button", { name: "Minimum total: 20,000.00" })).toBeVisible();
    await point(page.getByRole("group", { name: "Filters" }), 1000);
    await cap("Smart search read the sentence as filters only: dates from 1 January to today and a minimum total of 20,000.");
    await page.getByRole("button", { name: "Remove date to" }).click();
    await cap("The chips are ordinary filters, so they can be changed or removed. Results download as CSV.");
  });

  await step("7 reconciliation", async () => {
    await nav("Reconcile").click();
    await expect(h1("Reconcile")).toBeVisible();
    await page.getByLabel("Left file").pressSequentially("three-invoices.pdf", { delay: 40 });
    await page.getByLabel("Right file").pressSequentially("register.csv", { delay: 40 });
    await page.getByRole("button", { name: "Compare" }).click();
    await expect(page.getByRole("heading", { level: 2, name: /^three-invoices\.pdf against register\.csv/ })).toBeVisible({ timeout: 30_000 });
    await cap("The register lists the same three invoices. Reconciliation pairs them with the PDF's.");
    await point(page.getByRole("group", { name: /^Summary/ }), 1500);
    await page.getByRole("group", { name: /^Summary/ }).getByRole("button", { name: /differs/ }).click();
    await cap("Two match. One differs: B-2026-0002 is 22,869.44 in the PDF and 22,969.44 in the register, a hundred more. That is the planted mistake.", 1500);
    await cap("Register rows are invoices too, but not flagged as duplicates of the PDF's: comparing them is reconciliation's job.");
  });

  await step("8 operations", async () => {
    await nav("Operations").click();
    await expect(h1("Operations")).toBeVisible();
    await cap("Operations: waiting for review with the oldest, straight-through rate (approved with no person involved), and cost per document.");
    await cap("Cost per document reads Not recorded on local models; in cloud mode it shows the cost the API reported.");
    await page.getByRole("region", { name: "Why documents failed" }).scrollIntoViewIfNeeded();
    await cap("Documents by status, and why documents failed: here the password-protected file.");
    await page.getByRole("region", { name: "Time per stage" }).scrollIntoViewIfNeeded();
    await cap("Corrections by field, and time per stage at the median (p50) and the slow end (p95).");
  });

  await step("9 private mode (file only)", async () => {
    await showFile("compose.private.yaml");
    await cap("Private mode runs everything on this machine: the worker has no route out, and the services refuse to start with a cloud model configured.");
    await cap("scripts/check_private_mode.sh proves both on a separate fresh stack; it was not run for this recording (see docs/security.md).");
  });

  await step("10 evaluation summary", async () => {
    await showFile("docs/evaluation/SUMMARY.md");
    await cap("The evaluation summary, docs/evaluation/SUMMARY.md. Every number comes from the evaluation script run against this system through its public API.");
    const top = (n: number) => page.getByRole("table").nth(n).evaluate((el) => el.scrollIntoView({ block: "start" }));
    await top(0);
    await cap("96 held-out synthetic invoices all finished. Totals and currency score F1 1.00, line items 0.940; all fields right on 0.396 of them, the strict number.", 1500);
    await cap("On scans of the same invoices the strict number falls to 0.010, mostly line items. Real receipts: CORD totals F1 0.684, SROIE 0.944.", 1500);
    await top(1);
    await cap("Splitting: boundary F1 0.993 over 67 cut points. Reconciliation: 23 of 24 planted register errors found. A 1000-page PDF finished with no failures.", 1500);
    await scrollThrough(450, 3, 1800);
    await cap("Synthetic and real datasets are reported separately, failed documents stay in the denominator, and the full report is docs/evaluation/REPORT.md.", 1000);
    await cap("End of the walkthrough. README.md is the place to start.", 1500);
  });
} finally {
  const video = page.video();
  await ctx.close();
  await browser.close();
  console.log(`\nvideo: ${video ? await video.path() : "none"}`);
  console.log(`covered: ${done.join("; ")}`);
  if (failed.length) { console.log(`FAILED: ${failed.join("; ")}`); process.exitCode = 1; }
  if (liveId) console.log(`upload-live.pdf id: ${liveId} (make demo-clean erases it)`);
}
