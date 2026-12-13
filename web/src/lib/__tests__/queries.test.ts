import { pollInterval } from "@/lib/queries";

const file = (status: string) => ({ status }) as { status: "uploaded" | "processing" | "completed" | "failed" | "rejected" | "completed_with_errors" };

test("polls every 2 s while any file is uploaded or processing", () => {
  expect(pollInterval([file("completed"), file("processing")])).toBe(2000);
  expect(pollInterval([file("uploaded")])).toBe(2000);
  expect(pollInterval({ items: [file("processing")], total: 1 })).toBe(2000);
  expect(pollInterval(file("processing"))).toBe(2000);
});

test("stops polling when nothing is in flight", () => {
  expect(pollInterval([file("completed"), file("failed"), file("rejected"), file("completed_with_errors")])).toBe(false);
  expect(pollInterval({ items: [], total: 0 })).toBe(false);
  expect(pollInterval(file("completed"))).toBe(false);
  expect(pollInterval(undefined)).toBe(false);
});

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { nextPoll, useFile } from "@/lib/queries";
import { ApiError } from "@/lib/api";

const processing = { status: "processing" as const };

test("nextPoll backs off while refreshes fail and stops after about a minute without good data", () => {
  const ok = { status: "success" as const, data: processing, error: null, dataUpdatedAt: 0, errorUpdatedAt: 0 };
  expect(nextPoll(ok)).toBe(2000);
  const failing = (sinceGood: number) => ({ ...ok, status: "error" as const, error: new ApiError(503, "http_503"), errorUpdatedAt: sinceGood });
  expect(nextPoll(failing(2000))).toBe(2000);
  expect(nextPoll(failing(8000))).toBe(8000);
  expect(nextPoll(failing(61_000))).toBe(false);
});

test("nextPoll stops at once when the file is gone", () => {
  expect(nextPoll({ status: "error", data: processing, error: new ApiError(404, "not_found"), dataUpdatedAt: 0, errorUpdatedAt: 2000 })).toBe(false);
});

test("useFile stops polling when every refresh fails", async () => {
  vi.useFakeTimers();
  const body = { id: "f1", status: "processing", stages: [], documents: [] };
  const fetch = vi.fn()
    .mockResolvedValueOnce(new Response(JSON.stringify(body), { status: 200 }))
    .mockImplementation(async () => new Response(JSON.stringify({ code: "oops" }), { status: 500 }));
  vi.stubGlobal("fetch", fetch);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client }, children);
  renderHook(() => useFile("f1"), { wrapper });
  await vi.advanceTimersByTimeAsync(10 * 60_000);
  const calls = fetch.mock.calls.length;
  expect(calls).toBeGreaterThan(2);
  expect(calls).toBeLessThan(10);
  await vi.advanceTimersByTimeAsync(10 * 60_000);
  expect(fetch.mock.calls.length).toBe(calls);
  vi.useRealTimers();
  vi.unstubAllGlobals();
  client.clear();
});
