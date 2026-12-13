import { focusManager, onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ReviewScreen } from "@/components/review-screen";
import { INVOICE_KESTREL, INVOICE_V3 } from "@/mocks/invoices";
import type { InvoiceDetail } from "@/lib/types";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

type Call = { method: string; path: string; body: unknown; ifMatch: string | null };
let calls: Call[];
/** While set, writes (PATCH, POST) wait for it, so a test can act while a save is in flight. */
let hold: Promise<void> | null = null;

/** fetch stub: `routes` maps "METHOD /path" to a list of [status, body] answers, used in order (the last repeats). */
function serve(routes: Record<string, [number, unknown][]>) {
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit) => {
    const path = url.replace(/^\/api\/v1/, "").split("?")[0]!;
    const method = init.method ?? "GET";
    calls.push({ method, path, body: init.body ? JSON.parse(String(init.body)) : undefined, ifMatch: new Headers(init.headers).get("If-Match") });
    if (method !== "GET" && hold) await hold;
    const list = routes[`${method} ${path}`] ?? [[404, { code: "not_found" }]];
    const [status, body] = list.length > 1 ? list.shift()! : list[0]!;
    return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
  }));
}
const me = [[200, { id: "u", email: "r@x.example", role: "reviewer" }]] as [number, unknown][];
const ui = (id: string) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ReviewScreen id={id} /></QueryClientProvider>);
afterEach(() => { vi.unstubAllGlobals(); hold = null; });
const gets = () => calls.filter((c) => c.method === "GET" && c.path.startsWith("/invoices/")).length;

test("a 409 on save reloads the record and says someone else changed it", async () => {
  const theirs: InvoiceDetail = { ...INVOICE_V3, version: 4, invoice_number: "CPS-7731" };
  serve({ "GET /auth/me": me, "GET /invoices/inv-nw-7": [[200, INVOICE_V3], [200, theirs]], "PATCH /invoices/inv-nw-7": [[409, { code: "version_conflict" }]] });
  ui("inv-nw-7");
  const total = await screen.findByLabelText("Total");
  await userEvent.type(total, "1284.00{Enter}");
  expect(await screen.findByRole("alert")).toHaveTextContent(/someone else changed this invoice/i);
  expect(screen.getByRole("alert")).toHaveTextContent(/1284\.00/); // what did not save
  await waitFor(() => expect(screen.getByLabelText("Invoice number")).toHaveValue("CPS-7731"));
  expect(screen.getByLabelText("Total")).toHaveValue(""); // the stale draft is gone
  expect(calls.find((c) => c.method === "PATCH")!.ifMatch).toBe("3");
});

test("428 is reported as a bug, not as someone else's change", async () => {
  serve({ "GET /auth/me": me, "GET /invoices/inv-nw-7": [[200, INVOICE_V3]], "PATCH /invoices/inv-nw-7": [[428, { code: "precondition_required" }]] });
  ui("inv-nw-7");
  await userEvent.type(await screen.findByLabelText("Total"), "1284.00{Enter}");
  expect(await screen.findByRole("alert")).toHaveTextContent(/bug/i);
});

test("money goes out as strings in fields and line items", async () => {
  const saved = { ...INVOICE_KESTREL, version: 3 };
  serve({ "GET /auth/me": me, "GET /invoices/inv-nw-4": [[200, INVOICE_KESTREL]], "PATCH /invoices/inv-nw-4": [[200, saved]] });
  ui("inv-nw-4");
  const total = await screen.findByLabelText("Total");
  await userEvent.clear(total); await userEvent.type(total, "2587.68{Enter}");
  await waitFor(() => expect(calls.some((c) => c.method === "PATCH")).toBe(true));
  const amount = screen.getByLabelText("Line 4 amount");
  await userEvent.clear(amount); await userEvent.type(amount, "420.00{Enter}");
  await waitFor(() => expect(calls.filter((c) => c.method === "PATCH")).toHaveLength(2));
  const [first, second] = calls.filter((c) => c.method === "PATCH") as [Call, Call];
  expect(first.body).toEqual({ fields: { total: "2587.68" } });
  const items = (second.body as { line_items: Record<string, unknown>[]; fields?: unknown }).line_items;
  expect((second.body as { fields?: unknown }).fields).toBeUndefined();
  expect(items).toHaveLength(4);
  for (const li of items) for (const k of ["quantity", "unit_price", "amount"]) expect(typeof li[k]).toBe("string");
  expect(items[3]).toMatchObject({ position: 4, amount: "420.00", unit_price: "420.00", quantity: "1" });
  expect(second.ifMatch).toBe("3");
  expect(await screen.findByRole("status")).toHaveTextContent(/saved/i);
});

test("a and r do nothing while typing in a field, and act outside one", async () => {
  const approved = { ...INVOICE_KESTREL, review_status: "approved", version: 3 } as InvoiceDetail;
  serve({ "GET /auth/me": me, "GET /invoices/inv-nw-4": [[200, INVOICE_KESTREL]], "POST /invoices/inv-nw-4/approve": [[200, approved]], "POST /invoices/inv-nw-4/reject": [[200, approved]] });
  ui("inv-nw-4");
  const supplier = await screen.findByLabelText("Supplier");
  await userEvent.click(supplier);
  await userEvent.keyboard("ar");
  expect(calls.some((c) => c.method === "POST")).toBe(false);
  await userEvent.keyboard("{Control>}r{/Control}");
  expect(calls.some((c) => c.method === "POST")).toBe(false);
  expect(supplier).toHaveValue("Kestrel Facilities Managementar"); // the keys went into the field
  await userEvent.keyboard("{Escape}"); // undoes the draft
  await userEvent.keyboard("{Escape}"); // leaves the field: single keys work again
  expect(supplier).not.toHaveFocus();
  await userEvent.keyboard("r");
  expect(await screen.findByRole("dialog", { name: "Reject this invoice" })).toBeInTheDocument();
});

test("approve with open errors sends nothing and takes the reviewer to the first error", async () => {
  serve({ "GET /auth/me": me, "GET /invoices/inv-nw-4": [[200, INVOICE_KESTREL]], "POST /invoices/inv-nw-4/approve": [[409, { code: "open_errors" }]] });
  ui("inv-nw-4");
  expect(await screen.findByText("1 error open")).toBeInTheDocument();
  await userEvent.click(screen.getByLabelText("Supplier")); // somewhere else first
  await userEvent.click(screen.getByRole("button", { name: /approve/i }));
  expect(screen.getByRole("status")).toHaveTextContent("Fix the 1 open error before approving");
  await waitFor(() => expect(screen.getByLabelText("Line 4 amount")).toHaveFocus());
  expect(calls.some((c) => c.method === "POST")).toBe(false);
});

test("the server's 409 open_errors is still explained if it comes", async () => {
  const clean = { ...INVOICE_KESTREL, issues: [] };
  serve({ "GET /auth/me": me, "GET /invoices/inv-nw-4": [[200, clean]], "POST /invoices/inv-nw-4/approve": [[409, { code: "open_errors" }]] });
  ui("inv-nw-4");
  await userEvent.click(await screen.findByRole("button", { name: /approve/i }));
  expect(await screen.findByRole("alert")).toHaveTextContent(/fix the errors/i);
});

test("Enter saves field and line edits together in one PATCH, so neither is lost", async () => {
  serve({ "GET /auth/me": me, "GET /invoices/inv-nw-4": [[200, INVOICE_KESTREL]], "PATCH /invoices/inv-nw-4": [[200, { ...INVOICE_KESTREL, version: 3 }]] });
  ui("inv-nw-4");
  const total = await screen.findByLabelText("Total");
  await userEvent.clear(total); await userEvent.type(total, "2587.68");
  const amount = screen.getByLabelText("Line 4 amount");
  await userEvent.clear(amount); await userEvent.type(amount, "420.00{Enter}");
  await waitFor(() => expect(calls.filter((c) => c.method === "PATCH")).toHaveLength(1));
  const body = calls.find((c) => c.method === "PATCH")!.body as { fields: Record<string, unknown>; line_items: Record<string, unknown>[] };
  expect(body.fields).toEqual({ total: "2587.68" });
  expect(body.line_items[3]).toMatchObject({ amount: "420.00" });
});

test("approve is refused while edits are unsaved", async () => {
  serve({ "GET /auth/me": me, "GET /invoices/inv-nw-4": [[200, INVOICE_KESTREL]], "POST /invoices/inv-nw-4/approve": [[200, INVOICE_KESTREL]] });
  ui("inv-nw-4");
  const total = await screen.findByLabelText("Total");
  await userEvent.clear(total); await userEvent.type(total, "2587.68");
  total.blur();
  await userEvent.keyboard("a");
  expect(await screen.findByRole("alert")).toHaveTextContent(/unsaved/i);
  expect(calls.some((c) => c.method === "POST")).toBe(false);
});

test("returning to the window or reconnecting does not reload the invoice under a draft", async () => {
  serve({ "GET /auth/me": me, "GET /invoices/inv-nw-4": [[200, INVOICE_KESTREL]] });
  ui("inv-nw-4");
  const total = await screen.findByLabelText("Total");
  await userEvent.clear(total); await userEvent.type(total, "2587.68");
  const before = gets();
  act(() => { focusManager.setFocused(false); focusManager.setFocused(true); onlineManager.setOnline(false); onlineManager.setOnline(true); });
  await new Promise((r) => setTimeout(r, 50));
  expect(gets()).toBe(before);
  expect(total).toHaveValue("2587.68");
  act(() => focusManager.setFocused(undefined));
});

test("while a save is in flight inputs are read-only and a second Enter sends nothing", async () => {
  let release!: () => void;
  hold = new Promise((r) => { release = r; });
  serve({ "GET /auth/me": me, "GET /invoices/inv-nw-4": [[200, INVOICE_KESTREL]], "PATCH /invoices/inv-nw-4": [[200, { ...INVOICE_KESTREL, version: 3, total: "2587.68" }]] });
  ui("inv-nw-4");
  const total = await screen.findByLabelText("Total");
  await userEvent.clear(total); await userEvent.type(total, "2587.68{Enter}");
  await waitFor(() => expect(screen.getByLabelText("Supplier")).toHaveAttribute("readonly"));
  await userEvent.type(total, "{Enter}");
  await userEvent.type(screen.getByLabelText("Customer"), "x");
  expect(screen.getByLabelText("Customer")).toHaveValue("Northwind Finance Ltd");
  expect(calls.filter((c) => c.method === "PATCH")).toHaveLength(1);
  release();
  expect(await screen.findByRole("status")).toHaveTextContent(/saved total/i);
  expect(screen.getByLabelText("Supplier")).not.toHaveAttribute("readonly");
});

test("leaving by the File link with unsaved edits asks first", async () => {
  const confirm = vi.fn(() => false);
  serve({ "GET /auth/me": me, "GET /invoices/inv-nw-4": [[200, INVOICE_KESTREL]] });
  ui("inv-nw-4");
  vi.stubGlobal("confirm", confirm);
  const total = await screen.findByLabelText("Total");
  await userEvent.clear(total); await userEvent.type(total, "2587.68");
  await userEvent.click(screen.getByRole("link", { name: "File" }));
  expect(confirm).toHaveBeenCalledWith(expect.stringMatching(/unsaved/i));
  expect(screen.getByLabelText("Total")).toHaveValue("2587.68");
  const ev = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(ev);
  expect(ev.defaultPrevented).toBe(true);
});

test("approve sends the version, and a 409 reloads and says it was not approved", async () => {
  const clean = { ...INVOICE_KESTREL, issues: [] };
  const theirs = { ...clean, version: 3, total: "2587.68" };
  serve({ "GET /auth/me": me, "GET /invoices/inv-nw-4": [[200, clean], [200, theirs]], "POST /invoices/inv-nw-4/approve": [[409, { code: "version_conflict" }]] });
  ui("inv-nw-4");
  await userEvent.click(await screen.findByRole("button", { name: /approve/i }));
  expect(await screen.findByRole("alert")).toHaveTextContent(/someone else changed.*not approved/i);
  expect(calls.find((c) => c.method === "POST")!.ifMatch).toBe("2");
  await waitFor(() => expect(screen.getByLabelText("Total")).toHaveValue("2587.68"));
});

test("a 409 on a line save names the lines that were not saved", async () => {
  serve({ "GET /auth/me": me, "GET /invoices/inv-nw-4": [[200, INVOICE_KESTREL]], "PATCH /invoices/inv-nw-4": [[409, { code: "version_conflict" }]] });
  ui("inv-nw-4");
  const amount = await screen.findByLabelText("Line 4 amount");
  await userEvent.clear(amount); await userEvent.type(amount, "420.00{Enter}");
  expect(await screen.findByRole("alert")).toHaveTextContent(/line 4/i);
});

test("until the role is known the screen is read-only", async () => {
  serve({ "GET /auth/me": [[500, { code: "boom" }]], "GET /invoices/inv-nw-4": [[200, INVOICE_KESTREL]] });
  ui("inv-nw-4");
  expect(await screen.findByLabelText("Total")).toHaveAttribute("readonly");
  expect(screen.queryByRole("button", { name: /approve/i })).toBeNull();
});

test("a line issue with a bare line_items field (lines_sum_mismatch) still jumps to the lines", async () => {
  const inv = { ...INVOICE_KESTREL, issues: [{ id: "x", code: "lines_sum_mismatch", severity: "error" as const, field: "line_items", message: "line amounts do not add up to subtotal 2156.40", details: {}, resolved_at: null }] };
  serve({ "GET /auth/me": me, "GET /invoices/inv-nw-4": [[200, inv]] });
  ui("inv-nw-4");
  await userEvent.click(await screen.findByRole("button", { name: "Go to line item" }));
  expect(screen.getByLabelText("Line 1 amount")).toHaveFocus();
  expect(screen.queryByText(/line amounts do not add up to subtotal/)).toBeNull(); // the sentence, not the developer string
  expect(screen.getAllByText(/The lines add up to 2,156\.40, but the subtotal reads 2,156\.40\./).length).toBeGreaterThan(0);
});
