// Development-only invoices for the MSW mock API, and the fixtures the review-screen tests use.
// Each invoice is laid out as text lines with pixel boxes; the mock page-image route draws those
// lines, and evidence points at the same boxes, so highlights land on real text.
import type { Evidence, FieldMeta, InvoiceDetail, InvoiceHistory, LineItem } from "@/lib/types";

export const PAGE_W = 1240;
export const PAGE_H = 1754; // A4 at 150 DPI

export interface PageLine { id: string; page_no: number; bbox: [number, number, number, number]; text: string; size: number; weight: number }
export interface MockInvoice { detail: InvoiceDetail; lines: PageLine[]; rules: { page_no: number; y: number; double?: boolean }[]; blurred?: number[]; history: InvoiceHistory }

const money = new Intl.NumberFormat("en-GB", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const m = (s: string) => money.format(s as Intl.StringNumericLiteral);

function writer(out: PageLine[]) {
  const n: Record<number, number> = {};
  return (page_no: number, x: number, y: number, text: string, o: { size?: number; weight?: number; end?: boolean } = {}) => {
    const size = o.size ?? 20;
    const w = Math.round(text.length * size * 0.54);
    const x0 = o.end ? x - w : x;
    n[page_no] = (n[page_no] ?? 0) + 1;
    const line: PageLine = { id: `p${page_no}l${n[page_no]}`, page_no, bbox: [x0, y, x0 + w, y + Math.round(size * 1.3)], text, size, weight: o.weight ?? 400 };
    out.push(line);
    return line;
  };
}

const ev = (...ls: PageLine[]): Evidence[] =>
  ls.map((l) => ({ line_id: l.id, page_no: l.page_no, bbox: [l.bbox[0] - 6, l.bbox[1] - 4, l.bbox[2] + 6, l.bbox[3] + 4] }));

/** A field's signals as the server records them: every feature, 0/1 except ocr_conf. */
export const sig = (o: Partial<Record<string, number>>): Record<string, number> => ({
  bias: 1, grounded_exact: 1, grounded_fuzzy: 0, inferred: 0, ocr_conf: 0.97, agree: 1, disagree: 0, arith_ok: 0, arith_fail: 0,
  source_text_layer: 0, source_sheet: 0, ambiguous: 0, ...o,
} as Record<string, number>);

const meta = (confidence: number, evidence: Evidence[], raw_text: string | null, extra: Partial<FieldMeta> = {}): FieldMeta => ({
  // the scorer's real feature names (services/core pipeline/confidence.py features())
  confidence, source: "model", evidence, raw_text, signals: sig({}), rejected: null, notes: [], ...extra,
});

type Item = [description: string, qty: string, unit: string, amount: string];

/** A supplier invoice laid out like a real one. Returns the lines and evidence for each field. */
function layout(opts: {
  pages: number[]; supplier: [string, ...string[]]; title: string; number?: string; date: string; dateText?: string; customer: [string, ...string[]];
  items: Item[]; itemsPage?: (i: number) => number; totalsPage?: number; subtotal: string; tax: string; total: string | null; totalText?: string; currency: string; taxLabel?: string;
}) {
  const lines: PageLine[] = [];
  const rules: MockInvoice["rules"] = [];
  const t = writer(lines);
  const p1 = opts.pages[0]!;
  const supplier = t(p1, 100, 110, opts.supplier[0], { size: 34, weight: 600 });
  opts.supplier.slice(1).forEach((a, i) => t(p1, 100, 170 + i * 30, a, { size: 18 }));
  t(p1, 1140, 110, opts.title, { size: 40, weight: 600, end: true });
  t(p1, 820, 190, opts.title === "Credit note" ? "Credit note no." : "Invoice no.", { size: 18 });
  const number = opts.number ? t(p1, 1140, 190, opts.number, { size: 20, end: true, weight: 600 }) : null;
  t(p1, 820, 225, "Date", { size: 18 });
  const date = t(p1, 1140, 225, opts.dateText ?? opts.date, { size: 20, end: true });
  t(p1, 820, 260, "Currency", { size: 18 });
  const currency = t(p1, 1140, 260, opts.currency, { size: 20, end: true });
  t(p1, 100, 360, "Bill to", { size: 18, weight: 600 });
  const customer = t(p1, 100, 392, opts.customer[0], { size: 20 });
  opts.customer.slice(1).forEach((a, i) => t(p1, 100, 422 + i * 28, a, { size: 18 }));

  const rows: PageLine[][] = [];
  const headed = new Set<number>();
  const yAt: Record<number, number> = {};
  opts.items.forEach((it, i) => {
    const pg = opts.itemsPage?.(i) ?? p1;
    if (!headed.has(pg)) {
      headed.add(pg);
      const y0 = pg === p1 ? 560 : 140;
      t(pg, 100, y0, "Description", { size: 18, weight: 600 });
      t(pg, 760, y0, "Qty", { size: 18, weight: 600, end: true });
      t(pg, 930, y0, "Unit price", { size: 18, weight: 600, end: true });
      t(pg, 1140, y0, "Amount", { size: 18, weight: 600, end: true });
      rules.push({ page_no: pg, y: y0 + 34 });
      yAt[pg] = y0 + 56;
    }
    const y = yAt[pg]!;
    yAt[pg] = y + 46;
    rows.push([t(pg, 100, y, it[0]), t(pg, 760, y, it[1], { end: true }), t(pg, 930, y, m(it[2]), { end: true }), t(pg, 1140, y, m(it[3]), { end: true })]);
  });

  const tp = opts.totalsPage ?? p1;
  const ty = (yAt[tp] ?? 200) + 40;
  rules.push({ page_no: tp, y: ty - 16 });
  t(tp, 800, ty, "Subtotal", { size: 20 });
  const subtotal = t(tp, 1140, ty, m(opts.subtotal), { end: true });
  t(tp, 800, ty + 40, opts.taxLabel ?? "VAT 20%", { size: 20 });
  const tax = t(tp, 1140, ty + 40, m(opts.tax), { end: true });
  rules.push({ page_no: tp, y: ty + 82, double: true });
  t(tp, 800, ty + 100, "Total due", { size: 22, weight: 600 });
  const total = t(tp, 1140, ty + 100, opts.totalText ?? `${opts.currency} ${m(opts.total ?? "0")}`, { size: 22, weight: 600, end: true });
  t(tp, 100, ty + 220, "Payment within 30 days to the account shown on our remittance advice. Thank you for your business.", { size: 16 });

  const line_items: LineItem[] = opts.items.map((it, i) => ({
    position: i + 1, description: it[0], quantity: it[1], unit_price: it[2], amount: it[3], meta: { evidence: ev(...rows[i]!), notes: [], confidence: 0.96 },
  }));
  return { lines, rules, supplier, number, date, currency, customer, subtotal, tax, total, line_items };
}

const T0 = Date.now();
const ago = (min: number) => new Date(T0 - min * 60_000).toISOString();
const pages = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => ({ page_no: from + i, width: PAGE_W, height: PAGE_H }));
const counts = (issues: InvoiceDetail["issues"]) => ({
  error: issues.filter((i) => !i.resolved_at && i.severity === "error").length,
  warning: issues.filter((i) => !i.resolved_at && i.severity === "warning").length,
  info: issues.filter((i) => !i.resolved_at && i.severity === "info").length,
});
const run = (id: string, min: number, input: number, output: number, latency: number, local = false) => ({
  id, provider: local ? "local" : "claude", model: local ? "Qwen/Qwen3.5-9B" : "claude-opus-5-5", prompt_version: "3f9a2c71b04e", created_at: ago(min),
  usage: { input_tokens: input, output_tokens: output, cost_usd: local ? null : ((input * 4 + output * 20) / 1e6).toFixed(4), latency_ms: latency },
});

/* 1. Clean, auto-approved, one page. */
function halden(): MockInvoice {
  const L = layout({
    pages: [1], supplier: ["Halden Freight AS", "Havnegata 14, 1767 Halden, Norway", "Org. no. 918 442 031 MVA"], title: "Invoice", number: "INV-88213",
    date: "2026-11-28", dateText: "28 Nov 2026", customer: ["Northwind Finance Ltd", "4 Canal Wharf, Leeds LS11 5PS"], currency: "EUR", taxLabel: "VAT 25%",
    items: [["Groupage Oslo to Rotterdam, 4 pallets", "4", "310.00", "1240.00"], ["Fuel surcharge", "1", "180.00", "180.00"], ["Customs documentation", "2", "210.00", "420.00"]],
    subtotal: "1840.00", tax: "460.00", total: "2300.00",
  });
  const issues: InvoiceDetail["issues"] = [];
  return {
    lines: L.lines, rules: L.rules,
    detail: {
      id: "inv-halden", invoice_number: "INV-88213", invoice_date: "2026-11-28", supplier_name: "Halden Freight AS", customer_name: "Northwind Finance Ltd",
      subtotal: "1840.00", tax: "460.00", total: "2300.00", currency: "EUR", review_status: "auto_approved", needs_review: false, issue_counts: counts(issues),
      file_id: "f-halden", created_at: ago(298), line_items: L.line_items, issues, version: 1, review_threshold: 0.85,
      field_meta: {
        invoice_number: meta(0.98, ev(L.number!), "INV-88213"), invoice_date: meta(0.97, ev(L.date), "28 Nov 2026"),
        supplier_name: meta(0.99, ev(L.supplier), "Halden Freight AS"), customer_name: meta(0.96, ev(L.customer), "Northwind Finance Ltd"),
        subtotal: meta(0.97, ev(L.subtotal), "1,840.00"), tax: meta(0.97, ev(L.tax), "460.00"), total: meta(0.98, ev(L.total), "EUR 2,300.00"),
        currency: meta(0.99, ev(L.currency), "EUR"),
      },
      document: { id: "d-halden", file_id: "f-halden", page_from: 1, page_to: 1, doc_type: "invoice" }, pages: pages(1, 1),
    },
    history: { corrections: [], runs: [run("r-h1", 298, 3_412, 611, 8_940)] },
  };
}

/* 2. Two pages; the line items run onto page 2 and the totals are there. */
function brightline(): MockInvoice {
  const items: Item[] = [
    ["A4 copier paper 80gsm, box of 5 reams", "12", "21.40", "256.80"], ["Toner cartridge HP 59A", "4", "89.95", "359.80"],
    ["Ring binders A4, pack of 10", "6", "14.25", "85.50"], ["Desk organiser, black mesh", "3", "18.60", "55.80"],
    ["Whiteboard markers, assorted, pack of 12", "5", "9.80", "49.00"], ["Shredder bags 120 L, roll of 50", "2", "27.50", "55.00"],
    ["Ergonomic footrest", "2", "46.00", "92.00"], ["Delivery, next working day", "1", "12.50", "12.50"],
  ];
  const L = layout({
    pages: [1, 2], supplier: ["Brightline Office Supply Ltd", "Unit 9, Sheaf Park, Sheffield S2 4SU", "VAT GB 284 1172 06"], title: "Invoice", number: "BOS-20417",
    date: "2026-11-03", dateText: "03 November 2026", customer: ["Northwind Finance Ltd", "4 Canal Wharf, Leeds LS11 5PS"], currency: "GBP",
    items, itemsPage: (i) => (i < 6 ? 1 : 2), totalsPage: 2, subtotal: "966.40", tax: "193.28", total: "1159.68",
  });
  // rules.py writes line-level sums with a bare "line_items" field and no position
  const issues: InvoiceDetail["issues"] = [{ id: "is-b1", code: "lines_tax_inclusive", severity: "info", field: "line_items", message: "line amounts include tax", details: {}, resolved_at: null }];
  return {
    lines: L.lines, rules: L.rules,
    detail: {
      id: "inv-nw-1", invoice_number: "BOS-20417", invoice_date: "2026-11-03", supplier_name: "Brightline Office Supply Ltd", customer_name: "Northwind Finance Ltd",
      subtotal: "966.40", tax: "193.28", total: "1159.68", currency: "GBP", review_status: "auto_approved", needs_review: false, issue_counts: counts(issues),
      file_id: "f-northwind", created_at: ago(93), line_items: L.line_items, issues, version: 1, review_threshold: 0.85,
      field_meta: {
        invoice_number: meta(0.97, ev(L.number!), "BOS-20417"), invoice_date: meta(0.95, ev(L.date), "03 November 2026"),
        supplier_name: meta(0.98, ev(L.supplier), "Brightline Office Supply Ltd"), customer_name: meta(0.96, ev(L.customer), "Northwind Finance Ltd"),
        subtotal: meta(0.96, ev(L.subtotal), "966.40"), tax: meta(0.95, ev(L.tax), "193.28"), total: meta(0.97, ev(L.total), "GBP 1,159.68"),
        currency: meta(0.99, ev(L.currency), "GBP"),
      },
      document: { id: "d-nw-1", file_id: "f-northwind", page_from: 1, page_to: 2, doc_type: "invoice" }, pages: pages(1, 2),
    },
    history: { corrections: [], runs: [run("r-b1", 93, 6_870, 1_204, 14_310)] },
  };
}

/* 3. A blurred scan: totals do not add up, one line is wrong, and the supplier name is uncertain. */
function kestrel(): MockInvoice {
  const L = layout({
    pages: [4, 5, 6], supplier: ["Kestrel Facilities Management", "Riverside House, Wakefield WF1 2SR"], title: "Invoice", number: "KFM-2026-1187",
    date: "2026-11-14", dateText: "14/11/2026", customer: ["Northwind Finance Ltd", "4 Canal Wharf, Leeds LS11 5PS"], currency: "GBP",
    items: [["Office cleaning, November", "1", "1450.00", "1450.00"], ["Window cleaning, external", "2", "185.00", "370.00"],
      ["Washroom consumables", "1", "96.40", "96.40"], ["Carpet deep clean, 3rd floor", "1", "420.00", "240.00"]],
    totalsPage: 5, subtotal: "2156.40", tax: "431.28", total: "2867.68",
  });
  const issues: InvoiceDetail["issues"] = [
    // Messages are the server's developer strings (validation/rules.py); the UI writes sentences from code + details.
    { id: "is-k1", code: "line_amount_mismatch", severity: "error", field: "line_items[4].amount", message: "line 4: quantity x unit price differs from amount", details: { expected: "420.00", actual: "240.00" }, resolved_at: null },
    { id: "is-k2", code: "totals_mismatch", severity: "warning", field: "total", message: "subtotal + tax differs from total", details: { expected: "2587.68", actual: "2867.68" }, resolved_at: null },
    { id: "is-k3", code: "low_confidence", severity: "warning", field: "supplier_name", message: "supplier_name confidence 0.58 is below 0.85", details: { confidence: 0.58, threshold: 0.85 }, resolved_at: null },
    { id: "is-k4", code: "low_quality_scan", severity: "warning", field: null, message: "low quality scan", details: {}, resolved_at: null },
  ];
  const lowSupplier = meta(0.58, ev(L.supplier), "Kestre1 Facilities Managment", { signals: sig({ grounded_exact: 0, grounded_fuzzy: 1, ocr_conf: 0.64, agree: 0, disagree: 1 }) });
  return {
    lines: L.lines, rules: L.rules, blurred: [4],
    detail: {
      id: "inv-nw-4", invoice_number: "KFM-2026-1187", invoice_date: "2026-11-14", supplier_name: "Kestrel Facilities Management", customer_name: "Northwind Finance Ltd",
      subtotal: "2156.40", tax: "431.28", total: "2867.68", currency: "GBP", review_status: "needs_review", needs_review: true, issue_counts: counts(issues),
      file_id: "f-northwind", created_at: ago(92), line_items: L.line_items.map((li) => (li.position === 4 ? { ...li, meta: { ...li.meta, confidence: 0.71 } } : li)), issues, version: 2, review_threshold: 0.85,
      field_meta: {
        invoice_number: meta(0.9, ev(L.number!), "KFM-2026-1187"), invoice_date: meta(0.81, ev(L.date), "14/11/2026"), supplier_name: lowSupplier,
        customer_name: meta(0.88, ev(L.customer), "Northwind Finance Ltd"), subtotal: meta(0.86, ev(L.subtotal), "2,156.40"),
        tax: meta(0.87, ev(L.tax), "431.28"), total: meta(0.69, ev(L.total), "GBP 2,867.68", { signals: sig({ ocr_conf: 0.82, arith_fail: 1 }) }),
        currency: meta(0.95, ev(L.currency), "GBP"),
      },
      document: { id: "d-nw-4", file_id: "f-northwind", page_from: 4, page_to: 6, doc_type: "invoice" }, pages: pages(4, 6),
    },
    history: { corrections: [], runs: [run("r-k2", 91, 7_544, 980, 16_020), run("r-k1", 92, 7_544, 1_022, 41_200)] },
  };
}

/* 4. Version 3: no invoice number on the page, and the model's total was not in the text it cited. */
function corvid(): MockInvoice {
  const L = layout({
    pages: [7, 8, 9], supplier: ["Corvid Print & Signage Ltd", "12 Tanner Row, York YO1 6JB"], title: "Invoice", date: "2026-11-20", dateText: "20 Nov 2026",
    customer: ["Northwind Finance Ltd", "4 Canal Wharf, Leeds LS11 5PS"], currency: "GBP",
    items: [["Vinyl banner 3 × 1 m, full colour", "2", "145.00", "290.00"], ["Foamex boards A1", "6", "65.00", "390.00"], ["Design and artwork, hours", "3", "130.00", "390.00"]],
    totalsPage: 8, subtotal: "1070.00", tax: "214.00", total: null, totalText: "See statement",
  });
  const issues: InvoiceDetail["issues"] = [
    { id: "is-c1", code: "missing_field", severity: "error", field: "invoice_number", message: "invoice_number is missing", details: {}, resolved_at: null },
    { id: "is-c2", code: "missing_field", severity: "error", field: "total", message: "total is missing", details: {}, resolved_at: null },
    { id: "is-c3", code: "ungrounded_value", severity: "warning", field: "total", message: "candidate for total was rejected by grounding", details: {}, resolved_at: null },
    { id: "is-c4", code: "uncertain_split", severity: "warning", field: null, message: "uncertain split", details: {}, resolved_at: null },
  ];
  return {
    lines: L.lines, rules: L.rules,
    detail: {
      id: "inv-nw-7", invoice_number: null, invoice_date: "2026-11-20", supplier_name: "Corvid Print & Signage Ltd", customer_name: "Northwind Finance Ltd",
      subtotal: "1070.00", tax: "214.00", total: null, currency: "GBP", review_status: "needs_review", needs_review: true, issue_counts: counts(issues),
      file_id: "f-northwind", created_at: ago(91), line_items: L.line_items, issues, version: 3, review_threshold: 0.85,
      field_meta: {
        invoice_date: meta(0.94, ev(L.date), "20 Nov 2026"), supplier_name: meta(0.97, ev(L.supplier), "Corvid Print & Signage Ltd"),
        customer_name: meta(0.95, ev(L.customer), "Northwind Finance Ltd"), subtotal: meta(0.93, ev(L.subtotal), "1,070.00"), tax: meta(0.92, ev(L.tax), "214.00"),
        total: meta(0, [], "See statement", { rejected: { value: "1284.00", reason: "not_in_evidence" }, signals: sig({ grounded_exact: 0, ocr_conf: 0 }) }),
        currency: meta(0.96, ev(L.currency), "GBP"),
      },
      document: { id: "d-nw-7", file_id: "f-northwind", page_from: 7, page_to: 9, doc_type: "invoice" }, pages: pages(7, 9),
    },
    history: {
      corrections: [{ field_path: "customer_name", old_value: "Northwind Finance", new_value: "Northwind Finance Ltd", user_email: "j.lindqvist@northwind-finance.example", created_at: ago(40) }],
      runs: [run("r-c1", 91, 6_102, 905, 12_870)],
    },
  };
}

/* 3b. Page 3 of the Northwind batch: the model declined to read it. Contracts §9: an EMPTY invoice is kept
   so a person can enter the values against the page. */
function refused(): MockInvoice {
  const L = layout({
    pages: [3], supplier: ["Lumen Energy Ltd", "PO Box 812, Bristol BS1 9QR"], title: "Statement", number: "LE-55-30917", date: "2026-11-06", dateText: "6 Nov 2026",
    customer: ["Northwind Finance Ltd", "4 Canal Wharf, Leeds LS11 5PS"], currency: "GBP",
    items: [["Electricity, Canal Wharf, October", "1", "1904.12", "1904.12"], ["Standing charge, 31 days", "31", "0.62", "19.22"]], subtotal: "1923.34", tax: "96.17", total: "2019.51",
  });
  const required = ["invoice_number", "invoice_date", "supplier_name", "total", "currency"] as const;
  const issues: InvoiceDetail["issues"] = required.map((f, i) => ({ id: `is-r${i}`, code: "missing_field", severity: "error" as const, field: f, message: `${f} is missing`, details: {}, resolved_at: null }));
  const empty = (): FieldMeta => ({ confidence: 0, source: "model", evidence: [], raw_text: null, signals: {}, rejected: null, notes: ["extraction_refused"] });
  return {
    lines: L.lines, rules: L.rules,
    detail: {
      id: "inv-nw-3", invoice_number: null, invoice_date: null, supplier_name: null, customer_name: null, subtotal: null, tax: null, total: null, currency: null,
      review_status: "needs_review", needs_review: true, issue_counts: counts(issues), file_id: "f-northwind", created_at: ago(94), line_items: [], issues, version: 1, review_threshold: 0.85,
      field_meta: Object.fromEntries(["invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency"].map((f) => [f, empty()])),
      document: { id: "d-nw-3", file_id: "f-northwind", page_from: 3, page_to: 3, doc_type: "invoice" }, pages: pages(3, 3),
    },
    history: { corrections: [], runs: [] },
  };
}

/* 5. Credit note, approved, with a person's corrections. Negative amounts are expected here. */
function credit(): MockInvoice {
  const L = layout({
    pages: [1], supplier: ["Halden Freight AS", "Havnegata 14, 1767 Halden, Norway"], title: "Credit note", number: "CN-2291", date: "2026-12-02", dateText: "02.12.2026",
    customer: ["Northwind Finance Ltd", "4 Canal Wharf, Leeds LS11 5PS"], currency: "EUR", taxLabel: "VAT 25%",
    items: [["Credit for damaged pallet, INV-88213 line 1", "1", "-240.00", "-240.00"]], subtotal: "-240.00", tax: "-60.00", total: "-300.00",
  });
  const issues: InvoiceDetail["issues"] = [
    { id: "is-n1", code: "ambiguous_date", severity: "warning", field: "invoice_date", message: "invoice_date could be read day-first or month-first", details: {}, resolved_at: ago(15) },
  ];
  const human = (v: string, e: Evidence[]) => meta(1, e, v, { source: "human" });
  return {
    lines: L.lines, rules: L.rules,
    detail: {
      id: "inv-credit", invoice_number: "CN-2291", invoice_date: "2026-12-02", supplier_name: "Halden Freight AS", customer_name: "Northwind Finance Ltd",
      subtotal: "-240.00", tax: "-60.00", total: "-300.00", currency: "EUR", review_status: "approved", needs_review: false, issue_counts: counts(issues),
      file_id: "f-halden-cn", created_at: ago(19), line_items: L.line_items, issues, version: 4, review_threshold: 0.85,
      field_meta: {
        invoice_number: meta(0.97, ev(L.number!), "CN-2291"), invoice_date: { ...human("02.12.2026", ev(L.date)), notes: ["ambiguous_date"] }, supplier_name: human("Halden Frieght AS", ev(L.supplier)),
        customer_name: meta(0.95, ev(L.customer), "Northwind Finance Ltd"), subtotal: meta(0.96, ev(L.subtotal), "-240.00"), tax: meta(0.95, ev(L.tax), "-60.00"),
        total: meta(0.97, ev(L.total), "EUR -300.00"), currency: meta(0.99, ev(L.currency), "EUR"),
      },
      document: { id: "d-halden-cn", file_id: "f-halden-cn", page_from: 1, page_to: 1, doc_type: "credit_note" }, pages: pages(1, 1),
    },
    history: {
      corrections: [
        { field_path: "invoice_date", old_value: "2026-02-12", new_value: "2026-12-02", user_email: "m.okafor@northwind-finance.example", created_at: ago(15) },
        { field_path: "supplier_name", old_value: "Halden Frieght AS", new_value: "Halden Freight AS", user_email: "m.okafor@northwind-finance.example", created_at: ago(16) },
      ],
      runs: [run("r-n1", 19, 2_204, 433, 6_120, true)],
      decisions: [{ action: "approve", user_email: "m.okafor@northwind-finance.example", created_at: ago(14), reason: null }],
    },
  };
}

/* 6. From a spreadsheet row: evidence is a cell reference, there is no page image. */
function fenwick(): MockInvoice {
  const cell = (c: string, confidence = 1): FieldMeta => ({ ...meta(confidence, [{ cell: c, page_no: null, bbox: null }], null), source: "sheet", signals: sig({ source_sheet: 1, ocr_conf: 1 }) });
  const row = (r: number) => ({ evidence: ["A", "B", "C", "D"].map((c) => ({ cell: `Lines!${c}${r}`, page_no: null, bbox: null })), notes: [] });
  const issues: InvoiceDetail["issues"] = [];
  return {
    lines: [], rules: [],
    detail: {
      id: "inv-sheet", invoice_number: "FJ-0932", invoice_date: "2026-10-30", supplier_name: "Fenwick Joinery Ltd", customer_name: "Northwind Finance Ltd",
      subtotal: "3120.00", tax: "624.00", total: "3744.00", currency: "GBP", review_status: "auto_approved", needs_review: false, issue_counts: counts(issues),
      file_id: "f-register", created_at: ago(208), issues, version: 1, review_threshold: 0.85,
      line_items: [
        { position: 1, description: "Oak reception desk, made to measure", quantity: "1", unit_price: "2450.00", amount: "2450.00", meta: row(12) },
        { position: 2, description: "Fitting, two joiners, one day", quantity: "2", unit_price: "335.00", amount: "670.00", meta: row(13) },
      ],
      field_meta: {
        invoice_number: cell("Invoices!A7"), invoice_date: cell("Invoices!B7"), supplier_name: cell("Invoices!C7"), customer_name: cell("Invoices!D7"),
        subtotal: cell("Invoices!E7"), tax: cell("Invoices!F7"), total: cell("Invoices!G7"), currency: cell("Invoices!H7"),
      },
      document: { id: "d-register-7", file_id: "f-register", page_from: 1, page_to: 1, doc_type: "invoice" }, pages: [],
    },
    history: { corrections: [], runs: [] },
  };
}

/* More rows of the same register, so reconciling it against the Northwind PDFs has a bit of everything:
   BOS-20417 differs (tax, total, date), KFM-2026-1187 matches and is also entered twice. */
function registerRow(id: string, row: number, f: Pick<InvoiceDetail, "invoice_number" | "invoice_date" | "supplier_name" | "subtotal" | "tax" | "total">, file_id = "f-register"): MockInvoice {
  const inv = fenwick();
  const at = (col: string) => ({ ...inv.detail.field_meta.total!, evidence: [{ cell: `Invoices!${col}${row}`, page_no: null, bbox: null }] });
  inv.detail = {
    ...inv.detail, ...f, id, file_id, line_items: [], created_at: ago(208),
    field_meta: { invoice_number: at("A"), invoice_date: at("B"), supplier_name: at("C"), customer_name: at("D"), subtotal: at("E"), tax: at("F"), total: at("G"), currency: at("H") },
    document: { ...inv.detail.document, id: `d-${file_id}-${row}`, file_id },
  };
  return inv;
}

/** Last year's register: 26 GBP rows, so a search like "Currency: GBP" has more than one page of candidates. */
const ARCHIVE_SUPPLIERS = ["Brightline Office Supply Ltd", "Kestrel Facilities Management", "Corvid Print & Signage Ltd", "Fenwick Joinery Ltd"] as const;
const ARCHIVE_PREFIX = ["BOS", "KFM", "CPS", "FJ"] as const;
function archive(): MockInvoice[] {
  return Array.from({ length: 26 }, (_, i) => {
    const sub = (180 + ((i * 137) % 2400)).toFixed(2);
    const tax = (Number(sub) * 0.2).toFixed(2); // ponytail: mock data only, real money never goes through floats
    const total = (Number(sub) + Number(tax)).toFixed(2);
    const day = String(1 + ((i * 11) % 28)).padStart(2, "0");
    const month = String(1 + (i % 12)).padStart(2, "0");
    return registerRow(`inv-arch-${i + 1}`, 4 + i, {
      invoice_number: `${ARCHIVE_PREFIX[i % 4]!}-2025-${String(1001 + i * 7)}`, invoice_date: `2025-${month}-${day}`,
      supplier_name: ARCHIVE_SUPPLIERS[i % 4]!, subtotal: sub, tax, total,
    }, "f-register-2025");
  });
}

/** The second entry of the same supplier and number: the server flags it against the first (rules.py). */
function duplicate(inv: MockInvoice, original: string): MockInvoice {
  const issues: InvoiceDetail["issues"] = [{ id: `is-dup-${inv.detail.id}`, code: "duplicate_invoice", severity: "error", field: "invoice_number",
    message: "same supplier and invoice number as an earlier invoice", details: { original_invoice_id: original }, resolved_at: null }];
  inv.detail = { ...inv.detail, issues, issue_counts: counts(issues), review_status: "needs_review", needs_review: true, created_at: ago(207) };
  return inv;
}

export const seedInvoices = (): MockInvoice[] => [
  halden(), brightline(), refused(), kestrel(), corvid(), credit(), fenwick(),
  registerRow("inv-reg-bos", 8, { invoice_number: "BOS-20417", invoice_date: "2026-11-04", supplier_name: "Brightline Office Supply Ltd", subtotal: "966.40", tax: "229.28", total: "1195.68" }),
  registerRow("inv-reg-kfm", 9, { invoice_number: "KFM-2026-1187", invoice_date: "2026-11-14", supplier_name: "Kestrel Facilities Management", subtotal: "2156.40", tax: "431.28", total: "2867.68" }),
  ...archive(),
  duplicate(registerRow("inv-reg-kfm-2", 11, { invoice_number: "KFM 2026 1187", invoice_date: "2026-11-14", supplier_name: "Kestrel Facilities Management", subtotal: "2156.40", tax: "431.28", total: "2867.68" }), "inv-reg-kfm"),
];

/** The brief's test record: version 3, invoice number not found, total set aside by grounding. */
export const INVOICE_V3: InvoiceDetail = corvid().detail;
export const INVOICE_KESTREL: InvoiceDetail = kestrel().detail;
export const INVOICE_SHEET: InvoiceDetail = fenwick().detail;
export const INVOICE_CREDIT: InvoiceDetail = credit().detail;

const esc = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

/** Mock stand-in for the stored page PNG: an SVG of the same size with each line at its box. */
export function pageSvg(inv: MockInvoice, page_no: number): string {
  const texts = inv.lines.filter((l) => l.page_no === page_no).map((l) =>
    `<text x="${l.bbox[0]}" y="${l.bbox[1] + l.size}" font-size="${l.size}" font-weight="${l.weight}">${esc(l.text)}</text>`).join("");
  const rules = inv.rules.filter((r) => r.page_no === page_no).map((r) =>
    r.double ? `<path d="M100 ${r.y}H1140M100 ${r.y + 5}H1140" stroke="#222" stroke-width="1.5"/>` : `<path d="M100 ${r.y}H1140" stroke="#999" stroke-width="1"/>`).join("");
  const blur = inv.blurred?.includes(page_no);
  const first = inv.detail.pages[0]?.page_no === page_no;
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${PAGE_W}" height="${PAGE_H}" viewBox="0 0 ${PAGE_W} ${PAGE_H}">`
    + `<defs><filter id="b"><feGaussianBlur stdDeviation="0.9"/></filter></defs>`
    + `<rect width="100%" height="100%" fill="${blur ? "#f1f0ec" : "#fff"}"/>`
    + `<g font-family="Helvetica, Arial, sans-serif" fill="#1a1a1a"${blur ? ` filter="url(#b)" transform="rotate(0.4 620 877)"` : ""}>${rules}${texts}`
    + (first ? "" : `<text x="1140" y="80" font-size="16" text-anchor="end" fill="#666">continued</text>`)
    + `<text x="620" y="1690" font-size="14" text-anchor="middle" fill="#888">Page ${page_no - inv.detail.document.page_from + 1} of ${inv.detail.pages.length}</text></g></svg>`;
}

/** A page no invoice covers: a ruled sheet with its number, so page browsing has something to show. */
export function blankPageSvg(page_no: number, of: number): string {
  const rows = Array.from({ length: 9 }, (_, i) => `<path d="M100 ${420 + i * 120}H1140" stroke="#ddd" stroke-width="1"/>`).join("");
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${PAGE_W}" height="${PAGE_H}" viewBox="0 0 ${PAGE_W} ${PAGE_H}">`
    + `<rect width="100%" height="100%" fill="#fff"/><g font-family="Helvetica, Arial, sans-serif" fill="#1a1a1a">`
    + `<text x="100" y="160" font-size="34" font-weight="600">Statement of account</text><text x="100" y="210" font-size="18" fill="#666">Continuation sheet</text>${rows}`
    + `<text x="620" y="1690" font-size="14" text-anchor="middle" fill="#888">Page ${page_no} of ${of}</text></g></svg>`;
}
