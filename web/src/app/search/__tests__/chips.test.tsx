import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render as rtlRender, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ParsedQuery, SearchHit, SearchResponse } from "@/lib/types";
import SearchPage from "../page";

type Answer = Partial<Omit<SearchResponse, "parsed">> & { parsed?: Partial<ParsedQuery> | null };
let searches: URL[] = [];

/** Every GET /search answers with the next of `answers` (the last one repeats). */
function mockSearch(...answers: Answer[]) {
  searches = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const u = new URL(url, "http://localhost");
    if (!u.pathname.endsWith("/search")) return new Response(JSON.stringify({ code: "not_found" }), { status: 404 });
    searches.push(u);
    const a = answers.length > 1 ? answers.shift()! : answers[0]!;
    return new Response(JSON.stringify({ items: [], total: 0, parsed: null, ...a }), { status: 200, headers: { "content-type": "application/json" } });
  }));
}
const lastSearchParams = () => Object.fromEntries(searches.at(-1)!.searchParams);
const render = (ui: React.ReactNode) => rtlRender(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);
afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, "", "/"); });

const hit = (o: Partial<SearchHit>): SearchHit => ({
  id: "inv-1", invoice_number: "BOS-20417", invoice_date: "2026-11-03", supplier_name: "Brightline Office Supply Ltd", total: "1159.68", currency: "GBP",
  review_status: "auto_approved", needs_review: false, issue_counts: { error: 0, warning: 0, info: 0 }, file_id: "f-1", created_at: "2026-12-01T09:00:00Z", matched: "keyword", ...o,
});

test("smart search shows what was understood and lets the user change it", async () => {
  mockSearch({ parsed: { semantic_query: "catering", min_total: "500", date_from: "2026-07-01", date_to: "2026-09-30" }, items: [], total: 0 });
  render(<SearchPage />); await userEvent.type(screen.getByRole("searchbox"), "catering over 500 last quarter{Enter}");
  expect(await screen.findByRole("button", { name: /minimum total: 500/i })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: /remove minimum total/i }));
  expect(lastSearchParams()).not.toHaveProperty("min_total");
});

test("removing a chip searches again as a plain search with the other understood filters", async () => {
  mockSearch({ parsed: { semantic_query: "catering", min_total: "500", date_from: "2026-07-01", date_to: "2026-09-30" } }, { items: [] });
  render(<SearchPage />);
  await userEvent.click(screen.getByRole("button", { name: "Smart" }));
  await userEvent.type(screen.getByRole("searchbox"), "catering over 500 last quarter{Enter}");
  await userEvent.click(await screen.findByRole("button", { name: /remove minimum total/i }));
  await waitFor(() => expect(searches).toHaveLength(2));
  expect(Object.fromEntries(searches[0]!.searchParams)).toMatchObject({ q: "catering over 500 last quarter", mode: "smart" });
  // Not smart again: the server would put the removed filter straight back from a new parse.
  expect(lastSearchParams()).toMatchObject({ q: "catering", mode: "hybrid", date_from: "2026-07-01", date_to: "2026-09-30" });
  expect(lastSearchParams()).not.toHaveProperty("min_total");
  expect(screen.queryByRole("button", { name: /minimum total/i })).toBeNull();
  expect(screen.getByRole("button", { name: /^date from: 1 jul 2026/i })).toBeInTheDocument();
  expect(screen.getByText(/read .*catering over 500 last quarter/i)).toBeInTheDocument();
});

test("editing a chip searches with the new value", async () => {
  mockSearch({ parsed: { semantic_query: "catering", min_total: "500" } }, { items: [] });
  render(<SearchPage />);
  await userEvent.type(screen.getByRole("searchbox"), "catering over 500{Enter}");
  await userEvent.click(await screen.findByRole("button", { name: /minimum total: 500/i }));
  const input = screen.getByRole("textbox", { name: "Minimum total" });
  await userEvent.clear(input); await userEvent.type(input, "750{Enter}");
  await waitFor(() => expect(lastSearchParams()).toMatchObject({ min_total: "750", q: "catering" }));
  expect(await screen.findByRole("button", { name: /minimum total: 750/i })).toBeInTheDocument();
});

test("when smart search is rate-limited it says so and that these are normal results", async () => {
  mockSearch({ smart_limited: true, items: [hit({})], total: 1 });
  render(<SearchPage />);
  await userEvent.click(screen.getByRole("button", { name: "Smart" }));
  await userEvent.type(screen.getByRole("searchbox"), "office supplies over 500{Enter}");
  expect(await screen.findByText(/smart search is rate-limited/i)).toHaveTextContent(/normal search results/i);
  expect(lastSearchParams()).toMatchObject({ mode: "smart" });
});

test("smart search that reads no filters says the results are a normal search", async () => {
  mockSearch({ parsed: null, items: [hit({})], total: 1 });
  render(<SearchPage />);
  await userEvent.click(screen.getByRole("button", { name: "Smart" }));
  await userEvent.type(screen.getByRole("searchbox"), "office supplies{Enter}");
  expect(await screen.findByText(/could not read any filters/i)).toBeInTheDocument();
});

test("total is a count of ranked candidates, never of matches", async () => {
  mockSearch({ items: [hit({})], total: 57 });
  render(<SearchPage />);
  await userEvent.type(screen.getByRole("searchbox"), "office{Enter}");
  expect(await screen.findByText(/57 candidates/i)).toBeInTheDocument();
  expect(screen.queryByText(/\d+\s+match/i)).toBeNull();
  expect(screen.queryByText(/\d+\s+results?\b/i)).toBeNull();
});

test("each result says in words why it is there and links to its review screen", async () => {
  mockSearch({
    items: [
      hit({ id: "inv-1", invoice_number: "KFM-2026-1187", matched: "exact_id" }),
      hit({ id: "inv-2", invoice_number: "BOS-20417", matched: "semantic" }),
      hit({ id: "inv 3", invoice_number: null, matched: null }),
    ],
    total: 3,
  });
  render(<SearchPage />);
  await userEvent.type(screen.getByRole("searchbox"), "KFM-2026-1187{Enter}");
  const row = (await screen.findByRole("link", { name: "KFM-2026-1187" })).closest("tr")!;
  expect(row).toHaveTextContent(/exact invoice number/i);
  expect(screen.getByRole("link", { name: "KFM-2026-1187" })).toHaveAttribute("href", "/invoices/inv-1");
  expect(within(screen.getByRole("link", { name: "BOS-20417" }).closest("tr")!).getByText(/close in meaning/i)).toBeInTheDocument();
  const third = screen.getByRole("link", { name: /no invoice number/i });
  expect(third).toHaveAttribute("href", "/invoices/inv%203");
  expect(third.closest("tr")).toHaveTextContent(/fits the filters/i);
});

test("Add filter acts only on its button; picking in the list just selects", async () => {
  mockSearch({});
  render(<SearchPage />);
  await userEvent.selectOptions(screen.getByRole("combobox", { name: "Filter to add" }), "min_total");
  expect(screen.queryByRole("textbox", { name: "Minimum total" })).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Add filter" }));
  expect(screen.getByRole("textbox", { name: "Minimum total" })).toHaveFocus();
});

test("a wrong chip value says why, in text tied to the field", async () => {
  mockSearch({});
  render(<SearchPage />);
  await userEvent.selectOptions(screen.getByRole("combobox", { name: "Filter to add" }), "min_total");
  await userEvent.click(screen.getByRole("button", { name: "Add filter" }));
  const input = screen.getByRole("textbox", { name: "Minimum total" });
  await userEvent.type(input, "five hundred");
  expect(input).toHaveAttribute("aria-invalid", "true");
  expect(input).toHaveAccessibleDescription("Use a number like 500 or 1250.00");
  expect(screen.getByText("Use a number like 500 or 1250.00")).toBeVisible();
  expect(screen.getByRole("button", { name: "Apply" })).toBeDisabled();
});

test("removing the last chip of a words-free search sends nothing and clears the list", async () => {
  mockSearch({ parsed: { semantic_query: null, min_total: "500" }, items: [hit({})], total: 1 });
  render(<SearchPage />);
  await userEvent.click(screen.getByRole("button", { name: "Smart" }));
  await userEvent.type(screen.getByRole("searchbox"), "over 500{Enter}");
  expect(await screen.findByText(/1 candidate/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: /remove minimum total/i }));
  expect(searches).toHaveLength(1);
  expect(screen.queryByText(/candidate/)).toBeNull();
});

test("a typed search that answers after a later change does not overwrite it", async () => {
  searches = [];
  let release!: () => void;
  const held = new Promise<void>((r) => { release = r; });
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const u = new URL(url, "http://localhost");
    if (!u.pathname.endsWith("/search")) return new Response("{}", { status: 404 });
    searches.push(u);
    const smart = u.searchParams.get("mode") === "smart";
    if (smart) await held;
    const body = smart ? { items: [], total: 0, parsed: { semantic_query: "catering", min_total: "500" } } : { items: [hit({})], total: 1, parsed: null };
    return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
  }));
  render(<SearchPage />);
  await userEvent.click(screen.getByRole("button", { name: "Smart" }));
  await userEvent.type(screen.getByRole("searchbox"), "catering over 500{Enter}");
  // while the sentence is still being read, the person adds a filter
  await userEvent.selectOptions(screen.getByRole("combobox", { name: "Filter to add" }), "currency");
  await userEvent.click(screen.getByRole("button", { name: "Add filter" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Currency" }), "gbp{Enter}");
  expect(await screen.findByText(/1 candidate/)).toBeInTheDocument();
  release();
  await new Promise((r) => setTimeout(r, 20));
  expect(screen.queryByRole("button", { name: /minimum total/i })).toBeNull(); // the late parse was ignored
  expect(screen.getByRole("button", { name: /currency: GBP/i })).toBeInTheDocument();
  expect(screen.getByText(/1 candidate/)).toBeInTheDocument();
});

test("results page with Next and Previous, and the count says which candidates are shown", async () => {
  const page = (from: number) => Array.from({ length: 20 }, (_, i) => hit({ id: `inv-${from + i}`, invoice_number: `N-${from + i}` }));
  mockSearch({ items: page(0), total: 45 }, { items: page(20), total: 45 }, { items: page(0), total: 45 });
  render(<SearchPage />);
  await userEvent.type(screen.getByRole("searchbox"), "office{Enter}");
  expect(await screen.findByText("1–20 of 45 candidates, best first")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Next" }));
  expect(await screen.findByText("21–40 of 45 candidates, best first")).toBeInTheDocument();
  expect(lastSearchParams()).toMatchObject({ q: "office", offset: "20", limit: "20" });
  expect(screen.getByRole("link", { name: "N-20" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Previous" }));
  expect(await screen.findByText("1–20 of 45 candidates, best first")).toBeInTheDocument();
});
