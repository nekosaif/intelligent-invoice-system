import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import type { Stats } from "@/lib/types";
import OperationsPage from "../page";

function serve(stats: Stats) {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(stats), { status: 200, headers: { "content-type": "application/json" } })));
}
const ui = () => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><OperationsPage /></QueryClientProvider>);
afterEach(() => vi.unstubAllGlobals());

const STATS: Stats = {
  straight_through_rate: 0.6234, review_rate: 0.3766,
  corrections_by_field: { total: 14, "line_items.amount": 5 },
  stage_latency_ms: { extract: { p50: 9412.5, p95: 38020 }, inspect: { p50: 410, p95: 1250 } },
  cost_usd_per_document: "0.004210",
  documents_by_status: { completed: 1284, failed: 17 },
};

/** A key figure: the <dd> after its <dt>. */
const figure = (label: string) => screen.getByText(label, { selector: "dt" }).nextElementSibling;

test("the stats read as key figures and plain tables: rates as percentages, cost as sent, stages in pipeline order", async () => {
  serve(STATS);
  ui();
  await screen.findByRole("region", { name: "Time per stage" });
  expect(figure("Straight-through")).toHaveTextContent("62.3%");
  expect(figure("Went to review")).toHaveTextContent("37.7%");
  expect(figure("Cost per document")).toHaveTextContent("US$0.004210");
  expect(figure("Documents")).toHaveTextContent("1,301");
  expect(within(screen.getByRole("row", { name: /^line item amount/i })).getByRole("cell")).toHaveTextContent("5");
  const extract = within(screen.getByRole("row", { name: /^extracting/i })).getAllByRole("cell");
  expect(extract.map((c) => c.textContent)).toEqual(["9.4 s", "38.0 s"]);
  const stages = screen.getAllByRole("row").map((r) => r.textContent ?? "");
  expect(stages.findIndex((t) => t.startsWith("Checking file"))).toBeLessThan(stages.findIndex((t) => t.startsWith("Extracting")));
  expect(within(screen.getByRole("row", { name: /^done/i })).getByRole("cell")).toHaveTextContent("1,284");
});

test("with no invoices yet the rates say so instead of 0%", async () => {
  serve({ ...STATS, straight_through_rate: 0, review_rate: 0, documents_by_status: {}, cost_usd_per_document: null });
  ui();
  expect(await screen.findAllByText(/no invoices yet/i)).not.toHaveLength(0);
  expect(screen.queryByText("0.0%")).toBeNull();
  expect(figure("Cost per document")).toHaveTextContent("Not recorded");
});

test("contracts §9 extras: the backlog leads, failures are named, corrections are a rate of invoices", async () => {
  serve({ ...STATS, invoices_total: 200, review_backlog: { count: 41, oldest_created_at: new Date(Date.now() - 3 * 3_600_000).toISOString() },
    failures_by_code: { llm_refused: 9 }, cost_usd_total: "5.405640" });
  ui();
  await screen.findByRole("region", { name: "Time per stage" });
  expect(figure("Waiting for review")).toHaveTextContent("41");
  expect(screen.getByText(/oldest 3 hours ago/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "open the queue" })).toHaveAttribute("href", "/review");
  expect(within(screen.getByRole("row", { name: /declined to read/i })).getByRole("cell")).toHaveTextContent("9");
  expect(within(screen.getByRole("row", { name: /^total/i })).getAllByRole("cell").map((c) => c.textContent)).toEqual(["14", "7.0%"]);
  expect(screen.getByText("US$5.405640 in all, model spend")).toBeInTheDocument();
});
