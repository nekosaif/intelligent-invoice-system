import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { FileSummary, InvoiceSummary, Reconciliation } from "@/lib/types";
import ReconcilePage from "../page";

type Call = { method: string; path: string; body: unknown };
let calls: Call[] = [];

function serve(routes: Record<string, [number, unknown]>) {
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit) => {
    const path = url.replace(/^\/api\/v1/, "");
    const method = init.method ?? "GET";
    calls.push({ method, path, body: init.body ? JSON.parse(String(init.body)) : undefined });
    const key = Object.keys(routes).find((k) => `${method} ${path}`.startsWith(k));
    const [status, body] = key ? routes[key]! : [404, { code: "not_found" }];
    return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
  }));
}
afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, "", "/"); });

const file = (id: string, original_name: string, kind: FileSummary["kind"]): FileSummary => ({
  id, original_name, kind, size_bytes: 1000, status: "completed", error_code: null, page_count: 9, pages_done: 9, current_stage: null, duplicate_of: null,
  created_at: "2026-12-01T09:00:00Z", updated_at: "2026-12-01T09:00:00Z",
});
const inv = (id: string, invoice_number: string | null, file_id: string, supplier_name: string): InvoiceSummary => ({
  id, invoice_number, invoice_date: "2026-11-03", supplier_name, total: "1159.68", currency: "GBP", review_status: "auto_approved", needs_review: false,
  issue_counts: { error: 0, warning: 0, info: 0 }, file_id, created_at: "2026-12-01T09:00:00Z",
});
const REC: Reconciliation = {
  id: "rec-1", left_file_id: "f-nw", right_file_id: "f-reg", created_at: "2026-12-13T10:00:00Z",
  summary: { match: 1, mismatch: 1, missing_left: 2, missing_right: 1 },
  items: [
    { left_id: "inv-bos", right_id: "reg-bos", outcome: "mismatch", diffs: { total: ["1159.68", "1195.68"], invoice_date: ["2026-11-03", "2026-11-04"] }, notes: [] },
    { left_id: "inv-kfm", right_id: "reg-kfm", outcome: "match", diffs: {}, notes: [] },
    { left_id: "inv-corvid", right_id: null, outcome: "missing_right", diffs: {}, notes: [] },
    { left_id: null, right_id: "reg-fj", outcome: "missing_left", diffs: {}, notes: [] },
    { left_id: null, right_id: "reg-kfm-2", outcome: "missing_left", diffs: {}, notes: ["duplicate_on_side"] },
  ],
};

function routes(): Record<string, [number, unknown]> {
  return {
    "GET /auth/me": [200, { id: "u", email: "r@x.example", role: "reviewer" }],
    "GET /files?status=completed&limit": [200, { items: [file("f-nw", "northwind-batch.pdf", "pdf"), file("f-reg", "supplier-register.xlsx", "xlsx")], total: 2 }],
    "GET /files?status=completed_with_errors": [200, { items: [], total: 0 }],
    "POST /reconciliations": [201, { id: "rec-1" }],
    "GET /reconciliations/rec-1": [200, REC],
    "GET /invoices?file_id=f-nw": [200, { items: [inv("inv-bos", "BOS-20417", "f-nw", "Brightline Office Supply Ltd"), inv("inv-kfm", "KFM-2026-1187", "f-nw", "Kestrel"), inv("inv-corvid", null, "f-nw", "Corvid Print & Signage Ltd")], total: 3 }],
    "GET /invoices?file_id=f-reg": [200, { items: [inv("reg-bos", "BOS-20417", "f-reg", "Brightline Office Supply Ltd"), inv("reg-kfm", "KFM-2026-1187", "f-reg", "Kestrel"), inv("reg-fj", "FJ-0932", "f-reg", "Fenwick Joinery Ltd"), inv("reg-kfm-2", "KFM-2026-1187", "f-reg", "Kestrel")], total: 4 }],
  };
}
const ui = () => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ReconcilePage /></QueryClientProvider>);

async function compare() {
  ui();
  await waitFor(() => expect(document.querySelectorAll("datalist option[value='northwind-batch.pdf']")).toHaveLength(2));
  await userEvent.type(screen.getByLabelText("Left file"), "northwind-batch.pdf");
  await userEvent.type(screen.getByLabelText("Right file"), "supplier-register.xlsx");
  await userEvent.click(screen.getByRole("button", { name: "Compare" }));
}

test("comparing two files posts them and shows differing fields side by side", async () => {
  serve(routes());
  await compare();
  await waitFor(() => expect(calls.find((c) => c.method === "POST")?.body).toEqual({ left_file_id: "f-nw", right_file_id: "f-reg" }));
  const total = await screen.findByRole("row", { name: /^total/i });
  const [left, right] = within(total).getAllByRole("cell");
  expect(left).toHaveTextContent("1,159.68");
  expect(right).toHaveTextContent("1,195.68");
  const date = screen.getByRole("row", { name: /^invoice date/i });
  expect(within(date).getAllByRole("cell").map((c) => c.textContent)).toEqual(["3 Nov 2026", "4 Nov 2026"]);
  // both invoices of the pair are linked
  expect(screen.getAllByRole("link", { name: /BOS-20417/ }).map((a) => a.getAttribute("href"))).toEqual(["/invoices/inv-bos", "/invoices/reg-bos"]);
});

test("summary counts and one-sided rows name the file they are in", async () => {
  serve(routes());
  await compare();
  const summary = await screen.findByRole("group", { name: /summary/i });
  await waitFor(() => expect(summary).toHaveTextContent(/1\s*match/i));
  expect(summary).toHaveTextContent(/1\s*differ/i);
  expect(summary).toHaveTextContent(/1\s*only in northwind-batch\.pdf/i);
  expect(summary).toHaveTextContent(/2\s*only in supplier-register\.xlsx/i);
  // missing_right = only in the left file: the link is in the left column and the right one says so
  const corvid = screen.getByRole("link", { name: /no invoice number/i }).closest("tr")!;
  expect(within(corvid).getAllByRole("cell").map((c) => c.textContent)).toEqual([expect.stringMatching(/^No invoice number/), "Not in this file"]);
  const fj = screen.getByRole("link", { name: /FJ-0932/ }).closest("tr")!;
  expect(within(fj).getAllByRole("cell").map((c) => c.textContent)).toEqual(["Not in this file", expect.stringMatching(/^FJ-0932/)]);
});

test("notes are written in words", async () => {
  serve(routes());
  await compare();
  expect(await screen.findByText(/appears more than once in supplier-register\.xlsx/i)).toBeInTheDocument();
  expect(screen.queryByText(/duplicate_on_side/)).toBeNull();
});

test("the same file cannot be compared with itself", async () => {
  serve(routes());
  ui();
  await waitFor(() => expect(document.querySelectorAll("datalist option[value='northwind-batch.pdf']")).toHaveLength(2));
  await userEvent.type(screen.getByLabelText("Left file"), "northwind-batch.pdf");
  await userEvent.type(screen.getByLabelText("Right file"), "northwind-batch.pdf");
  expect(screen.getByRole("button", { name: "Compare" })).toBeDisabled();
  expect(screen.getByText(/two different files/i)).toBeInTheDocument();
});

test("two files with the same name can both be picked: the received time tells them apart", async () => {
  const r = routes();
  const older = { ...file("f-old", "northwind-batch.pdf", "pdf"), created_at: "2026-11-01T09:00:00Z" };
  r["GET /files?status=completed&limit"] = [200, { items: [file("f-nw", "northwind-batch.pdf", "pdf"), older], total: 2 }];
  serve(r);
  ui();
  await waitFor(() => expect(document.querySelectorAll("datalist option[value^='northwind-batch.pdf (received']")).toHaveLength(4));
  const [newer, old] = [...document.querySelectorAll<HTMLOptionElement>("#" + CSS.escape(screen.getByLabelText("Left file").getAttribute("list")!) + " option")].map((o) => o.value);
  await userEvent.type(screen.getByLabelText("Left file"), newer!);
  await userEvent.type(screen.getByLabelText("Right file"), old!);
  await userEvent.click(screen.getByRole("button", { name: "Compare" }));
  await waitFor(() => expect(calls.find((c) => c.method === "POST")?.body).toEqual({ left_file_id: "f-nw", right_file_id: "f-old" }));
});

test("names typed before the file list loads are picked up once it arrives", async () => {
  const r = routes();
  let release!: () => void;
  const ready = new Promise<void>((res) => { release = res; });
  serve(r);
  const inner = globalThis.fetch as unknown as (u: string, i: RequestInit) => Promise<Response>;
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit) => {
    if (url.includes("/files?status=completed&limit")) await ready; // hold the file list back
    return inner(url, init);
  }));
  ui();
  await userEvent.type(await screen.findByLabelText("Left file"), "northwind-batch.pdf");
  await userEvent.type(screen.getByLabelText("Right file"), "supplier-register.xlsx");
  expect(document.querySelectorAll("datalist option")).toHaveLength(0); // the list really has not arrived yet
  expect(screen.getByRole("button", { name: "Compare" })).toBeDisabled();
  release();
  await waitFor(() => expect(screen.getByRole("button", { name: "Compare" })).toBeEnabled());
  await userEvent.click(screen.getByRole("button", { name: "Compare" }));
  await waitFor(() => expect(calls.find((c) => c.method === "POST")?.body).toEqual({ left_file_id: "f-nw", right_file_id: "f-reg" }));
});
