import { seedInvoices } from "@/mocks/invoices";
import { search } from "@/mocks/search";

test("the mock has more than one page of candidates, so paging can be clicked through in dev and e2e", () => {
  const all = seedInvoices().map((i) => i.detail);
  const first = search(all, new URLSearchParams("mode=hybrid&currency=GBP&limit=20"));
  const second = search(all, new URLSearchParams("mode=hybrid&currency=GBP&limit=20&offset=20"));
  expect(first.total).toBeGreaterThan(20);
  expect(first.items).toHaveLength(20);
  expect(second.items.length).toBe(first.total - 20);
  expect(new Set([...first.items, ...second.items].map((h) => h.id)).size).toBe(first.total);
});
