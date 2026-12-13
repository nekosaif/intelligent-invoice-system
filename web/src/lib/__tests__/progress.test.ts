import { dismissAllFinished, eta, observe, resetProgress, useFinished } from "@/lib/progress";
import { renderHook } from "@testing-library/react";
import type { FileSummary } from "@/lib/types";

const f = (o: Partial<FileSummary>): FileSummary => ({ id: "f1", original_name: "big.pdf", kind: "pdf", size_bytes: 1, status: "processing", error_code: null, page_count: 1000,
  pages_done: 0, current_stage: "acquire", duplicate_of: null, created_at: "", updated_at: "", ...o });
afterEach(resetProgress);

test("time left comes from the pages read between polls", () => {
  const t0 = Date.parse("2026-12-13T10:00:00Z");
  observe([f({ pages_done: 100 })], t0);
  expect(eta(f({ pages_done: 100 }))).toBeNull(); // one sample says nothing about speed
  observe([f({ pages_done: 154 })], t0 + 2 * 60_000);
  expect(eta(f({ pages_done: 154 }))).toBe("about 32 min left at 27 pages a minute");
});

test("a file seen working and then done becomes a finished notice, once", () => {
  const { result, rerender } = renderHook(() => useFinished());
  observe([f({})]);
  observe([f({ status: "completed", invoice_counts: { total: 312, needs_review: 41, approved: 0, rejected: 0 } })]);
  rerender();
  expect(result.current).toEqual([{ id: "f1", name: "big.pdf", status: "completed", counts: { total: 312, needs_review: 41, approved: 0, rejected: 0 } }]);
  observe([f({ status: "completed" })]);
  rerender();
  expect(result.current).toHaveLength(1);
});

test("dismiss all clears every finished notice", () => {
  const { result, rerender } = renderHook(() => useFinished());
  observe([f({ id: "a" }), f({ id: "b" })]);
  observe([f({ id: "a", status: "completed" }), f({ id: "b", status: "failed" })]);
  rerender();
  expect(result.current).toHaveLength(2);
  dismissAllFinished();
  rerender();
  expect(result.current).toEqual([]);
});

test("a file first seen already done is not news", () => {
  const { result } = renderHook(() => useFinished());
  observe([f({ status: "completed" })]);
  expect(result.current).toEqual([]);
});

test("after the pages are read, progress is documents extracted, with time left once there is a rate", async () => {
  const { extractionProgress } = await import("@/lib/progress");
  const docs = (done: number) => Array.from({ length: 5 }, (_, i) => ({ status: i < done ? "completed" : "processing" }));
  const t0 = Date.parse("2026-12-13T10:00:00Z");
  const detail = (done: number) => ({ ...f({ page_count: 7, pages_done: 7 }), documents: docs(done) });
  observe([detail(1)], t0);
  expect(extractionProgress(detail(1))).toBe("1 of 5 documents extracted"); // nothing to measure a rate from yet
  observe([detail(3)], t0 + 60_000);
  expect(extractionProgress(detail(3))).toBe("3 of 5 documents extracted, about 1 min left");
  expect(extractionProgress({ ...detail(3), pages_done: 4 })).toBeNull(); // still reading pages: the page estimate applies
  expect(extractionProgress(detail(5))).toBeNull();
});
