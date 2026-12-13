// Development-only stand-ins for search, smart parsing, reconciliation and stats, over the mock invoices.
// Rough on purpose: enough to show every state the screens have, not a model of the real ranking.
import type { InvoiceDetail, ParsedQuery, Reconciliation, ReconciliationItem, SearchHit, SearchResponse, Stats } from "@/lib/types";
import { sumAmounts } from "@/lib/money";

/** Words a meaning search would connect to each supplier. */
const MEANING: Record<string, string[]> = {
  "Halden Freight AS": ["freight", "shipping", "transport", "haulage", "delivery", "pallet", "logistics"],
  "Brightline Office Supply Ltd": ["office", "stationery", "supplies", "paper", "toner", "printer"],
  "Kestrel Facilities Management": ["cleaning", "facilities", "maintenance", "repairs", "janitorial", "building"],
  "Corvid Print & Signage Ltd": ["print", "printing", "signage", "banner", "signs", "posters", "marketing"],
  "Fenwick Joinery Ltd": ["furniture", "desk", "joinery", "carpentry", "fit-out", "fitting", "wood"],
};
const STOP = new Set(["the", "a", "an", "for", "of", "and", "or", "from", "in", "on", "with", "to", "over", "under", "above", "below", "more", "less", "than", "last", "this", "quarter", "month", "invoices", "invoice"]);
const norm = (s: string) => s.toUpperCase().replace(/[^A-Z0-9]/g, "");
const words = (s: string) => s.toLowerCase().split(/[^a-z0-9-]+/).filter(Boolean);

const TODAY = new Date();
const ymd = (d: Date) => d.toISOString().slice(0, 10);
const MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"];

/** What an LLM might read from a sentence. Returns null when it finds nothing to filter on. */
export function parseSentence(q: string): ParsedQuery | null {
  const p: ParsedQuery = { semantic_query: null, supplier: null, date_from: null, date_to: null, min_total: null, max_total: null, currency: null };
  let rest = ` ${q.toLowerCase()} `;
  const take = (re: RegExp, f: (m: RegExpExecArray) => void) => { const m = re.exec(rest); if (m) { f(m); rest = rest.replace(m[0], " "); } };
  take(/\b(?:over|above|more than|at least)\s+[£€$]?(\d+(?:\.\d+)?)/, (m) => { p.min_total = m[1]!; });
  take(/\b(?:under|below|less than|at most)\s+[£€$]?(\d+(?:\.\d+)?)/, (m) => { p.max_total = m[1]!; });
  take(/\blast quarter\b/, () => {
    const q0 = Math.floor(TODAY.getUTCMonth() / 3) * 3;
    p.date_from = ymd(new Date(Date.UTC(TODAY.getUTCFullYear(), q0 - 3, 1)));
    p.date_to = ymd(new Date(Date.UTC(TODAY.getUTCFullYear(), q0, 0)));
  });
  take(new RegExp(`\\b(?:in )?(${MONTHS.join("|")})\\b`), (m) => {
    const i = MONTHS.indexOf(m[1]!);
    const y = TODAY.getUTCFullYear() - (i > TODAY.getUTCMonth() ? 1 : 0);
    p.date_from = ymd(new Date(Date.UTC(y, i, 1)));
    p.date_to = ymd(new Date(Date.UTC(y, i + 1, 0)));
  });
  take(/\b(gbp|eur|usd)\b|([£€])/, (m) => { p.currency = m[1]?.toUpperCase() ?? (m[2] === "£" ? "GBP" : "EUR"); });
  take(/\bfrom ([a-z][a-z&]+(?: [a-z&]+)?)\b/, (m) => {
    const s = Object.keys(MEANING).find((n) => n.toLowerCase().startsWith(m[1]!));
    if (s) p.supplier = s; else rest += ` ${m[1]}`;
  });
  const left = words(rest).filter((w) => !STOP.has(w));
  p.semantic_query = left.length ? left.join(" ") : null;
  const found = Object.entries(p).some(([k, v]) => k !== "semantic_query" && v !== null);
  return found ? p : null;
}

const SMART_PER_MINUTE = 3; // the server allows 10; fewer here so the limited state is easy to reach
let smartCalls: number[] = [];

export function search(all: InvoiceDetail[], params: URLSearchParams): SearchResponse {
  const get = (k: string) => params.get(k) || null;
  let q = get("q") ?? "";
  let parsed: ParsedQuery | null = null;
  let smart_limited: boolean | undefined;
  const explicit = { supplier: get("supplier"), date_from: get("date_from"), date_to: get("date_to"), min_total: get("min_total"), max_total: get("max_total"), currency: get("currency") };
  const f = { ...explicit };
  if (get("mode") === "smart") {
    smartCalls = smartCalls.filter((t) => Date.now() - t < 60_000);
    if (smartCalls.length >= SMART_PER_MINUTE) smart_limited = true;
    else {
      smartCalls.push(Date.now());
      parsed = parseSentence(q);
      if (parsed) {
        q = parsed.semantic_query ?? "";
        for (const k of Object.keys(f) as (keyof typeof f)[]) f[k] ??= parsed[k]; // explicit filters win, as on the server
      }
    }
  }
  const mode = get("mode") === "keyword" || get("mode") === "semantic" ? get("mode") : "hybrid";
  const status = get("status");
  const num = (s: string | null) => (s === null ? null : Number(s)); // ponytail: mock only, real money never becomes a float
  const pool = all.filter((d) =>
    (!f.supplier || d.supplier_name?.toLowerCase().includes(f.supplier.toLowerCase()))
    && (!f.date_from || (d.invoice_date ?? "") >= f.date_from) && (!f.date_to || (d.invoice_date ?? "9") <= f.date_to)
    && (f.min_total === null || (num(d.total) ?? -Infinity) >= num(f.min_total)!) && (f.max_total === null || (num(d.total) ?? Infinity) <= num(f.max_total)!)
    && (!f.currency || d.currency === f.currency.toUpperCase()) && (!status || d.review_status === status));

  const qw = words(q).filter((w) => !STOP.has(w));
  const hits: { d: InvoiceDetail; matched: SearchHit["matched"]; score: number }[] = [];
  for (const d of pool) {
    if (!q) { hits.push({ d, matched: null, score: 0 }); continue; }
    const text = [d.invoice_number, d.supplier_name, d.customer_name, ...d.line_items.map((l) => l.description)].join(" ").toLowerCase();
    if (d.invoice_number && norm(d.invoice_number) === norm(q)) { hits.push({ d, matched: "exact_id", score: 100 }); continue; }
    const kw = mode !== "semantic" && qw.length > 0 && qw.every((w) => text.includes(w));
    const sem = mode !== "keyword" && qw.some((w) => MEANING[d.supplier_name ?? ""]?.some((m) => m.startsWith(w) || w.startsWith(m)));
    const tri = mode !== "semantic" && !kw && qw.some((w) => w.length >= 4 && (norm(d.invoice_number ?? "").includes(norm(w).slice(0, 4)) || text.includes(w.slice(0, 4))));
    if (kw || sem || tri) hits.push({ d, matched: kw && sem ? "both" : kw ? "keyword" : sem ? "semantic" : "trigram", score: kw && sem ? 3 : kw ? 2 : sem ? 1.5 : 1 });
  }
  hits.sort((a, b) => b.score - a.score || (b.d.invoice_date ?? "").localeCompare(a.d.invoice_date ?? ""));
  const limit = Number(get("limit") ?? 20), offset = Number(get("offset") ?? 0);
  const items = hits.slice(offset, offset + limit).map(({ d, matched }): SearchHit => ({
    id: d.id, invoice_number: d.invoice_number, invoice_date: d.invoice_date, supplier_name: d.supplier_name, total: d.total, currency: d.currency,
    review_status: d.review_status, needs_review: d.needs_review, issue_counts: d.issue_counts, file_id: d.file_id, created_at: d.created_at, version: d.version, matched,
  }));
  return { items, total: hits.length, parsed, ...(smart_limited ? { smart_limited } : {}) };
}

/** Spec §9 step 1 and 3 only (pair by number, then diff); the server also pairs leftovers by supplier, total and date. */
export function reconcile(id: string, leftFile: string, rightFile: string, all: InvoiceDetail[]): Reconciliation {
  const L = all.filter((d) => d.file_id === leftFile), R = all.filter((d) => d.file_id === rightFile);
  const key = (d: InvoiceDetail) => (d.invoice_number ? norm(d.invoice_number) : null);
  const used = new Set<string>();
  const seenL = new Set<string>(), seenR = new Set<string>();
  const items: ReconciliationItem[] = [];
  for (const a of L) {
    const k = key(a);
    const dup = k !== null && seenL.has(k);
    if (k) seenL.add(k);
    const b = dup ? undefined : R.find((r) => !used.has(r.id) && key(r) === k && k !== null);
    if (!b) { items.push({ left_id: a.id, right_id: null, outcome: "missing_right", diffs: {}, notes: dup ? ["duplicate_on_side"] : [] }); continue; }
    used.add(b.id);
    const diffs: ReconciliationItem["diffs"] = {};
    for (const f of ["total", "subtotal", "tax"] as const) {
      const x = a[f], y = b[f];
      if (x !== null && y !== null && Math.abs(Number(x) - Number(y)) > 0.01) diffs[f] = [x, y];
    }
    if (a.invoice_date && b.invoice_date && a.invoice_date !== b.invoice_date) diffs.invoice_date = [a.invoice_date, b.invoice_date];
    if (a.currency && b.currency && a.currency !== b.currency) diffs.currency = [a.currency, b.currency];
    if (a.line_items.length && b.line_items.length) {
      if (a.line_items.length !== b.line_items.length) diffs.line_count = [String(a.line_items.length), String(b.line_items.length)];
      const sa = sumAmounts(a.line_items.map((l) => l.amount)), sb = sumAmounts(b.line_items.map((l) => l.amount));
      if (sa !== sb) diffs.line_sum = [sa, sb];
    }
    items.push({ left_id: a.id, right_id: b.id, outcome: Object.keys(diffs).length ? "mismatch" : "match", diffs, notes: [] });
  }
  for (const b of R) {
    if (used.has(b.id)) continue;
    const k = key(b);
    const dup = k !== null && (seenR.has(k) || items.some((i) => i.right_id && key(R.find((r) => r.id === i.right_id)!) === k));
    if (k) seenR.add(k);
    items.push({ left_id: null, right_id: b.id, outcome: "missing_left", diffs: {}, notes: dup ? ["duplicate_on_side"] : [] });
  }
  const count = (o: ReconciliationItem["outcome"]) => items.filter((i) => i.outcome === o).length;
  return {
    id, left_file_id: leftFile, right_file_id: rightFile, created_at: new Date().toISOString(),
    summary: { match: count("match"), mismatch: count("mismatch"), missing_left: count("missing_left"), missing_right: count("missing_right") },
    items,
  };
}

export const STATS: Stats = {
  straight_through_rate: 0.6182,
  review_rate: 0.3818,
  corrections_by_field: { total: 41, supplier_name: 27, invoice_date: 22, "line_items.amount": 16, tax: 11, invoice_number: 9, currency: 4, "line_items.description": 3 },
  stage_latency_ms: {
    inspect: { p50: 412.5, p95: 1_240 }, acquire: { p50: 3_820, p95: 41_300 }, segment: { p50: 1_180, p95: 6_900 },
    extract: { p50: 9_412.5, p95: 38_020 }, verify: { p50: 7_850, p95: 29_400 }, ground: { p50: 96, p95: 410 },
    repair: { p50: 11_200, p95: 44_800 }, score: { p50: 38, p95: 120 }, persist: { p50: 64, p95: 310 },
    validate: { p50: 2_180, p95: 5_600 }, index: { p50: 6_350, p95: 18_900 },
  },
  cost_usd_per_document: "0.004210",
  invoices_total: 1_284,
  cost_usd_total: "5.405640",
  failures_by_code: { llm_refused: 9, ocr_unavailable: 5, llm_timeout: 3, corrupt: 1 }, // file-level codes too, as api/stats.py sends them
  documents_by_status: { completed: 1_284, failed: 17, processing: 6, pending: 23 },
};
