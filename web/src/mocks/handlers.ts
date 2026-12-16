import { http, HttpResponse } from "msw/http";
import type { FieldName, FileDetail, FileStatus, FileSummary, InvoiceDetail, InvoicePatch, InvoiceSummary, Issue, Me, Reconciliation, ReconciliationCreate, StageName } from "@/lib/types";
import { apiUrl } from "@/lib/api";
import { lineCheck, sumAmounts } from "@/lib/money";
import { validateSegments } from "@/lib/segments";
import { doc, run, seed, uid } from "./fixtures";
import { blankPageSvg, pageSvg, seedInvoices, type MockInvoice } from "./invoices";
import { reconcile, search, STATS } from "./search";

const files: FileDetail[] = seed();
const me: Me = { id: "u-1", email: "m.okafor@northwind-finance.example", role: "reviewer" };
let signedIn = true;
let lastTick = Date.now();

/** Contracts §9: what each file's invoices are waiting for, and how many of its documents failed. */
function counted<T extends FileDetail | FileSummary>(f: T): T {
  const mine = invoices.filter((i) => i.detail.file_id === f.id).map((i) => i.detail);
  const by = (st: InvoiceDetail["review_status"]) => mine.filter((d) => d.review_status === st).length;
  const docs = "documents" in f ? f.documents : find(f.id)?.documents ?? [];
  return { ...f, invoice_counts: { total: mine.length, needs_review: by("needs_review"), approved: by("approved"), rejected: by("rejected") }, documents_failed: docs.filter((d) => d.status === "failed").length };
}
const summary = ({ stages: _s, documents: _d, run_no: _r, ...rest }: FileDetail): FileSummary => counted(rest);
const err = (status: number, code: string) => HttpResponse.json({ code }, { status });

function finishRunning(f: FileDetail) {
  for (const r of f.stages) if (r.status === "running") { r.status = "succeeded"; r.duration_ms = Date.now() - Date.parse(r.started_at); }
}
function begin(f: FileDetail, stage: StageName, document_id: string | null = null) {
  f.stages.push({ ...run(stage, 0, 0, { document_id, run_no: f.run_no }), status: "running", duration_ms: null });
  if (!document_id) f.current_stage = stage;
}

/** Document-scoped runs for the documents being (re)processed, like the real per-document workflow. */
function perDocument(f: FileDetail, stage: StageName) {
  for (const d of f.documents) if (d.status === "processing") begin(f, stage, d.id);
  f.current_stage = stage;
}

/** Moves in-flight files along one step per ~1.5 s of wall time, so polling has something to show. */
function tick() {
  if (Date.now() - lastTick < 1500) return;
  lastTick = Date.now();
  for (const f of files) {
    if (f.status === "uploaded") { f.status = "processing"; begin(f, "inspect"); continue; }
    if (f.status !== "processing") continue;
    f.updated_at = new Date().toISOString();
    switch (f.current_stage) {
      case "inspect":
        finishRunning(f); f.page_count = f.kind === "image" ? 1 : 5; begin(f, "acquire"); break;
      case "acquire":
        f.pages_done = Math.min(f.page_count ?? 0, f.pages_done + 8);
        if (f.pages_done >= (f.page_count ?? 0)) { finishRunning(f); begin(f, "segment"); }
        break;
      case "segment":
        finishRunning(f);
        if (!f.documents.length) f.documents = [doc(1, f.page_count ?? 1, "pending")];
        for (const d of f.documents) if (d.status === "pending") d.status = "processing";
        perDocument(f, "extract");
        break;
      case "extract":
        finishRunning(f); perDocument(f, "validate"); break;
      case "validate":
        finishRunning(f); perDocument(f, "index"); break;
      default:
        finishRunning(f);
        for (const d of f.documents) if (d.status !== "completed") { d.status = "completed"; d.invoice_id = uid("i"); d.error_code = null; }
        f.status = "completed"; f.current_stage = null; f.error_code = null;
    }
  }
}

/** Like the server: stages of the current run only, unless ?all_runs=true (contracts §1). */
const currentRun = (f: FileDetail): FileDetail => ({ ...f, stages: f.stages.filter((s) => s.run_no === f.run_no) });

const find = (id: string | readonly string[] | undefined) => files.find((f) => f.id === id);

const invoices: MockInvoice[] = seedInvoices();

/** Documents finished by the mock pipeline get random invoice ids; show them as a copy of the clean invoice. */
function findInvoice(id: string): MockInvoice | undefined {
  const known = invoices.find((i) => i.detail.id === id);
  if (known || !id.startsWith("i-")) return known;
  const copy = seedInvoices()[0]!;
  copy.detail = { ...copy.detail, id };
  invoices.push(copy);
  return copy;
}

const reconciliations: Reconciliation[] = [];

const invoiceSummary = ({ id, invoice_number, invoice_date, supplier_name, total, currency, review_status, needs_review, issue_counts, file_id, created_at, version }: InvoiceDetail): InvoiceSummary =>
  ({ id, invoice_number, invoice_date, supplier_name, total, currency, review_status, needs_review, issue_counts, file_id, created_at, version });

const REQUIRED: FieldName[] = ["invoice_number", "invoice_date", "supplier_name", "total", "currency"];
const OPTIONAL: FieldName[] = ["customer_name", "subtotal", "tax"];

/** A small stand-in for the server's re-validation after a correction (spec §8, the rules a correction can change). */
function revalidate(d: InvoiceDetail) {
  const now = new Date().toISOString();
  const recomputed = new Set(["missing_field", "line_amount_mismatch", "totals_mismatch"]);
  // issues already resolved stay as history; open ones are kept unless re-checked here or settled by a person
  const kept = d.issues.filter((i) => i.resolved_at || (!recomputed.has(i.code) && !(i.field && d.field_meta[i.field as FieldName]?.source === "human")));
  const fresh: Issue[] = [];
  // Developer strings, as the server writes them (validation/rules.py); field paths and details per contracts §9.
  const add = (code: string, severity: Issue["severity"], field: string | null, message: string, details: Record<string, unknown> = {}) =>
    fresh.push({ id: uid("is"), code, severity, field, message, details, resolved_at: null });
  for (const f of REQUIRED) if (d[f] === null) add("missing_field", "error", f, `${f} is missing`);
  for (const f of OPTIONAL) if (d[f] === null) add("missing_field", "warning", f, `${f} is missing`);
  d.line_items.forEach((li) => {
    const c = lineCheck(li.quantity, li.unit_price, li.amount);
    if (c) add("line_amount_mismatch", "error", `line_items[${li.position}].amount`, `line ${li.position}: quantity x unit price differs from amount`, { expected: c.expected, actual: li.amount });
  });
  const st = d.subtotal !== null && d.tax !== null ? sumAmounts([d.subtotal, d.tax]) : null;
  if (st !== null && d.total !== null && lineCheck("1", st, d.total)) add("totals_mismatch", "warning", "total", "subtotal + tax differs from total", { expected: st, actual: d.total });
  const resolved = d.issues.filter((i) => !i.resolved_at && !kept.includes(i) && !fresh.some((f) => f.code === i.code && f.field === i.field)).map((i) => ({ ...i, resolved_at: now }));
  d.issues = [...kept, ...fresh, ...resolved];
  const open = d.issues.filter((i) => !i.resolved_at);
  d.issue_counts = { error: 0, warning: 0, info: 0 };
  for (const i of open) d.issue_counts[i.severity] += 1;
  d.needs_review = open.some((i) => i.severity !== "info");
  if (d.needs_review && d.review_status === "auto_approved") d.review_status = "needs_review";
}

/** Contracts §9: approve and reject take an optional { reason } of at most 500 characters. */
async function reasonOf(request: Request): Promise<string | null> {
  const body = (await request.json().catch(() => null)) as { reason?: string } | null;
  return body?.reason?.slice(0, 500) || null;
}

/** Contracts §9: the review queue puts invoices that need review first, then the oldest. */
const queueOrder = (a: InvoiceDetail, b: InvoiceDetail) => Number(b.needs_review) - Number(a.needs_review) || a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id);

function decide(inv: MockInvoice, action: "approve" | "reject", reason: string | null) {
  // like api/invoices.py: a decision sets review_status only; needs_review keeps meaning "has an open error or warning"
  inv.detail = { ...inv.detail, review_status: action === "approve" ? "approved" : "rejected", version: inv.detail.version + 1 };
  inv.history.decisions = [{ action, user_email: me.email, created_at: new Date().toISOString(), reason }, ...(inv.history.decisions ?? [])];
}

/** PATCH, approve and reject all need If-Match: <version> (contracts §8, ruling R45). */
function versionProblem(request: Request, inv: MockInvoice) {
  const ifMatch = request.headers.get("If-Match");
  if (ifMatch === null) return err(428, "precondition_required");
  if (Number(ifMatch) !== inv.detail.version) return err(409, "version_conflict");
  return null;
}

export const handlers = [
  http.post(apiUrl("/auth/login"), async ({ request }) => {
    const body = (await request.json()) as { password?: string };
    if (body.password === "wrong") return err(401, "invalid_credentials");
    signedIn = true;
    return HttpResponse.json(me);
  }),
  http.post(apiUrl("/auth/logout"), () => { signedIn = false; return new HttpResponse(null, { status: 204 }); }),
  http.all(apiUrl("/auth/demo"), () => err(404, "not_found")), // the open demo is off; e2e/mock/auth.spec.ts turns it on
  http.get(apiUrl("/auth/me"), () => (signedIn ? HttpResponse.json(me) : err(401, "unauthorized"))),

  http.get(apiUrl("/files"), ({ request }) => {
    if (!signedIn) return err(401, "unauthorized");
    tick();
    const q = new URL(request.url).searchParams;
    const status = q.get("status") as FileStatus | null;
    const limit = Math.min(100, Number(q.get("limit") ?? 50));
    const offset = Number(q.get("offset") ?? 0);
    const all = files.filter((f) => !status || f.status === status).sort((a, b) => b.created_at.localeCompare(a.created_at));
    return HttpResponse.json({ items: all.slice(offset, offset + limit).map(summary), total: all.length });
  }),

  http.get(apiUrl("/files/:id"), ({ params, request }) => {
    tick();
    const f = find(params.id);
    if (!f) return err(404, "not_found");
    return HttpResponse.json(counted(new URL(request.url).searchParams.get("all_runs") === "true" ? f : currentRun(f)));
  }),

  http.post(apiUrl("/files"), async ({ request }) => {
    const form = await request.formData();
    const parts = form.getAll("files") as File[];
    if (parts.length > 50) return err(422, "too_many_files");
    const created = parts.map((p) => {
      const kind = p.name.match(/\.(xlsx|xls|csv)$/i)?.[1]?.toLowerCase() as FileDetail["kind"] ?? (/\.pdf$/i.test(p.name) ? "pdf" : "image");
      const now = new Date().toISOString();
      const f: FileDetail = {
        id: uid("f"), original_name: p.name, kind, size_bytes: p.size, status: "uploaded", error_code: null,
        page_count: null, pages_done: 0, current_stage: null, duplicate_of: null, created_at: now, updated_at: now,
        stages: [], documents: [], run_no: 1,
      };
      // the real server sniffs content; here a name containing "locked" stands in for an encrypted PDF
      if (/locked/i.test(p.name)) Object.assign(f, { status: "rejected", error_code: "encrypted" });
      files.unshift(f);
      return summary(f);
    });
    return HttpResponse.json(created, { status: 202 });
  }),

  http.post(apiUrl("/files/:id/reprocess"), async ({ params, request }) => {
    const f = find(params.id);
    if (!f) return err(404, "not_found");
    if (f.status === "processing" || f.status === "uploaded") return err(409, "busy");
    const { only_failed = true } = ((await request.json().catch(() => ({}))) ?? {}) as { only_failed?: boolean };
    f.run_no += 1; f.status = "processing"; f.error_code = null;
    for (const d of f.documents) if (!only_failed || d.status === "failed") { d.status = "processing"; d.error_code = null; }
    if (f.documents.length) perDocument(f, "extract"); else { f.pages_done = 0; begin(f, "inspect"); }
    return HttpResponse.json(currentRun(f), { status: 202 });
  }),

  http.put(apiUrl("/files/:id/segments"), async ({ params, request }) => {
    const f = find(params.id);
    if (!f) return err(404, "not_found");
    if (f.status === "processing" || f.status === "uploaded") return err(409, "busy");
    const { segments } = (await request.json()) as { segments: [number, number][] };
    if (validateSegments(segments, f.page_count ?? 0)) return err(422, "bad_range");
    const keep = new Map(f.documents.map((d) => [`${d.page_from}-${d.page_to}`, d]));
    f.documents = segments.map(([a, b]) => keep.get(`${a}-${b}`) ?? doc(a, b, "pending"));
    f.run_no += 1; f.status = "processing";
    for (const d of f.documents) if (d.status === "pending") d.status = "processing";
    perDocument(f, "extract");
    return HttpResponse.json(currentRun(f), { status: 202 });
  }),

  http.get(apiUrl("/invoices"), ({ request }) => {
    const q = new URL(request.url).searchParams;
    const v = (k: string) => q.get(k) || null;
    const nr = v("needs_review"), st = v("review_status"), sup = v("supplier")?.toLowerCase(), code = v("issue_code");
    const all = invoices.map((i) => i.detail).filter((d) =>
      (!v("file_id") || d.file_id === v("file_id")) && (nr === null || d.needs_review === (nr === "true")) && (!st || d.review_status === st)
      && (!sup || !!d.supplier_name?.toLowerCase().includes(sup))
      && (!v("date_from") || (d.invoice_date ?? "") >= v("date_from")!) && (!v("date_to") || (d.invoice_date ?? "9") <= v("date_to")!)
      && (!code || d.issues.some((i) => !i.resolved_at && i.code === code)))
      // the server's three orders: queue (sort=queue or needs_review), document order with file_id, else newest first
      .sort(v("sort") === "queue" || nr === "true" ? queueOrder
        : v("file_id") ? (a, b) => a.document.page_from - b.document.page_from || a.id.localeCompare(b.id)
        : (a, b) => b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id));
    const limit = Math.min(100, Number(q.get("limit") ?? 50)), offset = Number(q.get("offset") ?? 0);
    return HttpResponse.json({ items: all.slice(offset, offset + limit).map(invoiceSummary), total: all.length });
  }),

  http.get(apiUrl("/invoices/:id"), ({ params }) => {
    const inv = findInvoice(String(params.id));
    return inv ? HttpResponse.json(inv.detail) : err(404, "not_found");
  }),

  http.patch(apiUrl("/invoices/:id"), async ({ params, request }) => {
    const inv = findInvoice(String(params.id));
    if (!inv) return err(404, "not_found");
    const stale = versionProblem(request, inv);
    if (stale) return stale;
    const body = (await request.json()) as InvoicePatch;
    const d: InvoiceDetail = structuredClone(inv.detail);
    const at = new Date().toISOString();
    const corrections = [];
    for (const [k, v] of Object.entries(body.fields ?? {}) as [FieldName, string | null][]) {
      if (d[k] === v) continue;
      corrections.push({ field_path: k, old_value: d[k], new_value: v, user_email: me.email, created_at: at });
      d[k] = v;
      d.field_meta[k] = { ...(d.field_meta[k] ?? { evidence: [], raw_text: null, signals: {}, notes: [] }), confidence: 1, source: "human", rejected: null };
    }
    if (body.line_items) {
      body.line_items.forEach((li) => {
        const old = d.line_items.find((o) => o.position === li.position);
        for (const c of ["description", "quantity", "unit_price", "amount"] as const) {
          if (old && old[c] !== li[c]) corrections.push({ field_path: `line_items[${li.position}].${c}`, old_value: old[c], new_value: li[c], user_email: me.email, created_at: at });
        }
      });
      d.line_items = body.line_items;
    }
    // Contracts §9 confirm: the value stays, becomes a person's, and its doubt is resolved.
    for (const path of body.confirm ?? []) {
      const k = path as FieldName;
      if (!(k in d.field_meta) && !(k in d)) return err(422, "invalid_request");
      corrections.push({ field_path: k, old_value: d[k], new_value: d[k], user_email: me.email, created_at: at });
      d.field_meta[k] = { ...(d.field_meta[k] ?? { evidence: [], raw_text: null, signals: {}, notes: [] }), confidence: 1, source: "human", rejected: null };
      d.issues = d.issues.map((i) => (i.field === k && !i.resolved_at && (i.code === "low_confidence" || i.code === "ungrounded_value") ? { ...i, resolved_at: at } : i));
    }
    const valueChanged = corrections.some((c) => c.old_value !== c.new_value);
    revalidate(d);
    if (valueChanged) d.review_status = "needs_review"; // like the server: any applied correction sends it back to review, even with no open issue
    if (corrections.length) inv.history.decisions = [{ action: "correct" as const, user_email: me.email, created_at: at, reason: null }, ...(inv.history.decisions ?? [])];
    d.version += 1;
    inv.detail = d;
    inv.history.corrections.unshift(...corrections.reverse());
    return HttpResponse.json(d);
  }),

  http.post(apiUrl("/invoices/:id/approve"), async ({ params, request }) => {
    const inv = findInvoice(String(params.id));
    if (!inv) return err(404, "not_found");
    const stale = versionProblem(request, inv);
    if (stale) return stale;
    if (inv.detail.issues.some((i) => !i.resolved_at && i.severity === "error")) return err(409, "open_errors");
    decide(inv, "approve", await reasonOf(request));
    return HttpResponse.json(inv.detail);
  }),

  http.post(apiUrl("/invoices/:id/reject"), async ({ params, request }) => {
    const inv = findInvoice(String(params.id));
    if (!inv) return err(404, "not_found");
    const stale = versionProblem(request, inv);
    if (stale) return stale;
    decide(inv, "reject", await reasonOf(request));
    return HttpResponse.json(inv.detail);
  }),

  http.get(apiUrl("/invoices/:id/history"), ({ params }) => {
    const inv = findInvoice(String(params.id));
    return inv ? HttpResponse.json(inv.history) : err(404, "not_found");
  }),

  // Mock only: an SVG drawn from the fixture's lines stands in for the stored PNG, at the same pixel size.
  http.get(apiUrl("/files/:id/pages/:n/image"), ({ params }) => {
    const n = Number(params.n);
    const inv = invoices.find((i) => i.detail.document.file_id === params.id && i.detail.pages.some((p) => p.page_no === n));
    const f = find(params.id);
    // pages with no invoice (a cover sheet, a big statement run) still exist: draw a plain numbered page
    if (!inv && (!f || n < 1 || n > (f.page_count ?? 0))) return err(404, "not_found");
    return new HttpResponse(inv ? pageSvg(inv, n) : blankPageSvg(n, f!.page_count ?? n), { headers: { "Content-Type": "image/svg+xml", "Cache-Control": "private, no-store" } });
  }),
  http.get(apiUrl("/search"), ({ request }) => HttpResponse.json(search(invoices.map((i) => i.detail), new URL(request.url).searchParams))),

  http.post(apiUrl("/reconciliations"), async ({ request }) => {
    if (me.role === "viewer") return err(403, "forbidden");
    const body = (await request.json()) as ReconciliationCreate;
    if (!find(body.left_file_id) || !find(body.right_file_id)) return err(404, "not_found");
    const rec = reconcile(uid("rec"), body.left_file_id, body.right_file_id, invoices.map((i) => i.detail));
    reconciliations.push(rec);
    return HttpResponse.json({ id: rec.id }, { status: 201 });
  }),

  http.get(apiUrl("/reconciliations/:id"), ({ params }) => {
    const rec = reconciliations.find((r) => r.id === params.id);
    return rec ? HttpResponse.json(rec) : err(404, "not_found");
  }),

  http.get(apiUrl("/stats"), () => {
    const all = invoices.map((i) => i.detail);
    // like api/stats.py: the backlog is invoices awaiting a decision (review_status), the oldest by created_at
    const waiting = all.filter((d) => d.review_status === "needs_review").sort((a, b) => a.created_at.localeCompare(b.created_at));
    return HttpResponse.json({ ...STATS, review_backlog: { count: waiting.length, oldest_created_at: waiting[0]?.created_at ?? null } });
  }),
];
