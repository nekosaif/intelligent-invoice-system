"use client";
import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { observe } from "./progress";
import { api, ApiError } from "./api";
import { isInFlight } from "./labels";
import type { FileDetail, FileList, FileStatus, InvoiceDetail, InvoiceHistory, InvoiceList, InvoiceSummary, Me, Reconciliation, SearchResponse, Stats } from "./types";

type HasStatus = { status: FileStatus };
type Polled = HasStatus | HasStatus[] | { items: HasStatus[]; total?: number } | undefined;

/** Spec §12: poll every 2 s while anything is uploaded or processing; stop otherwise. */
export function pollInterval(data: Polled): number | false {
  if (!data) return false;
  const files = Array.isArray(data) ? data : "items" in data ? data.items : [data];
  return files.some((f) => isInFlight(f.status)) ? 2000 : false;
}

const GIVE_UP_MS = 60_000;

/**
 * pollInterval plus failure handling. A failed refresh keeps the old data (still "processing"),
 * so on its own it would poll forever. Back off by doubling (2, 4, 8, 16, 32 s), stop after a
 * minute without good data, and stop at once on 404 or 401. A manual retry that succeeds resumes.
 */
export function nextPoll(state: { status: string; data: Polled; error: unknown; dataUpdatedAt: number; errorUpdatedAt: number }): number | false {
  const base = pollInterval(state.data);
  if (base === false || state.status !== "error") return base;
  if (state.error instanceof ApiError && (state.error.status === 404 || state.error.status === 401)) return false;
  const sinceGood = state.errorUpdatedAt - state.dataUpdatedAt;
  return sinceGood > GIVE_UP_MS ? false : Math.max(base, sinceGood);
}

export interface FilesFilter { status?: FileStatus; limit?: number; offset?: number }

export function useFiles(filter: FilesFilter = {}) {
  const qs = new URLSearchParams();
  if (filter.status) qs.set("status", filter.status);
  qs.set("limit", String(filter.limit ?? 50));
  qs.set("offset", String(filter.offset ?? 0));
  const q = useQuery({
    queryKey: ["files", filter],
    queryFn: ({ signal }) => api.get<FileList>(`/files?${qs}`, { signal }),
    refetchInterval: (q) => nextPoll(q.state),
    placeholderData: (prev) => prev,
  });
  useEffect(() => { if (q.data) observe(q.data.items); }, [q.data]); // reading speed and "finished" notices
  return q;
}

/** Every run's stages, so a file reprocessed for one document still shows how its pages were read. */
export function useFile(id: string, enabled = true) {
  const q = useQuery({
    queryKey: ["file", id],
    queryFn: ({ signal }) => api.get<FileDetail>(`/files/${encodeURIComponent(id)}?all_runs=true`, { signal }),
    refetchInterval: (q) => nextPoll(q.state),
    enabled: enabled && !!id,
  });
  useEffect(() => { if (q.data) observe([q.data]); }, [q.data]);
  return q;
}

/**
 * Reprocess and segment edits answer with the current run's stages only (contracts §1).
 * Keep the earlier runs already on screen until the next poll brings the full history.
 */
export function withEarlierRuns(fresh: FileDetail, old: FileDetail | undefined): FileDetail {
  return { ...fresh, stages: [...(old?.stages.filter((s) => s.run_no < fresh.run_no) ?? []), ...fresh.stages] };
}

export function useMe() {
  return useQuery({ queryKey: ["me"], queryFn: () => api.get<Me>("/auth/me"), staleTime: 5 * 60_000 });
}

const RANK = { viewer: 0, reviewer: 1, admin: 2 } as const;
export const roleAllows = (role: Me["role"] | undefined, min: Me["role"]) => role !== undefined && RANK[role] >= RANK[min];

export const invoicePath = (id: string) => `/invoices/${encodeURIComponent(id)}`;

/**
 * Never refetched behind the reviewer's back: a reload would replace the record under their drafts.
 * Someone else's change surfaces as a 409 on save, approve or reject, which reloads and says so.
 */
export function useInvoice(id: string) {
  return useQuery({
    queryKey: ["invoice", id],
    queryFn: ({ signal }) => api.get<InvoiceDetail>(invoicePath(id), { signal }),
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
}

export function useInvoiceHistory(id: string, enabled: boolean) {
  return useQuery({ queryKey: ["invoice", id, "history"], queryFn: ({ signal }) => api.get<InvoiceHistory>(`${invoicePath(id)}/history`, { signal }), enabled });
}

/** Runs only when the search changes; never on window focus, since a smart search spends a rate-limited parse. */
export function useSearch(qs: string | null) {
  return useQuery({
    queryKey: ["search", qs],
    queryFn: ({ signal }) => api.get<SearchResponse>(`/search?${qs}`, { signal }),
    enabled: qs !== null,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
    placeholderData: (prev) => prev,
  });
}

export function useReconciliation(id: string | null) {
  return useQuery({
    queryKey: ["reconciliation", id],
    queryFn: ({ signal }) => api.get<Reconciliation>(`/reconciliations/${encodeURIComponent(id!)}`, { signal }),
    enabled: id !== null,
    staleTime: Infinity, // a reconciliation is a snapshot
  });
}

export function useStats() {
  return useQuery({ queryKey: ["stats"], queryFn: ({ signal }) => api.get<Stats>("/stats", { signal }) });
}

/**
 * The review queue is keyed on the decision state, review_status=needs_review: a decided invoice leaves it, and
 * an approved invoice that an edit sent back to review comes back. The API's needs_review flag means "has an open
 * error or warning" and a decision does not change it, so it cannot define the queue. sort=queue puts invoices
 * with open problems first, then oldest first (contracts §9).
 */
export const QUEUE_QS = "review_status=needs_review&sort=queue";
export const queueListHref = (fileId?: string) => `/review?${QUEUE_QS}${fileId ? `&file_id=${encodeURIComponent(fileId)}` : ""}`;

/** How many invoices wait for a person, for the nav: the same count as Operations' backlog. Cheap: one row, the total is what counts. */
export function useReviewCount() {
  return useQuery({
    queryKey: ["invoices", "count", "queue"],
    queryFn: ({ signal }) => api.get<InvoiceList>(`/invoices?${QUEUE_QS}&limit=1`, { signal }).then((d) => d.total),
    staleTime: 30_000,
  });
}

/** A page of a list of invoices (the review queue, a file's invoices). `qs` is the query string without limit/offset. */
export function useInvoiceList(qs: string, limit: number, offset: number, enabled = true) {
  return useQuery({
    queryKey: ["invoices", qs, limit, offset],
    queryFn: ({ signal }) => api.get<InvoiceList>(`/invoices?${qs}${qs ? "&" : ""}limit=${limit}&offset=${offset}`, { signal }),
    enabled,
    placeholderData: (prev) => prev,
  });
}

/** Every page of a list (100 at a time, the API's maximum), for joins that must not stop at the first page. */
export async function fetchAll<T>(path: string, signal?: AbortSignal, cap = 5_000): Promise<T[]> {
  const out: T[] = [];
  for (let offset = 0; offset < cap; offset += 100) {
    const page = await api.get<{ items: T[]; total: number }>(`${path}${path.includes("?") ? "&" : "?"}limit=100&offset=${offset}`, { signal });
    out.push(...page.items);
    if (out.length >= page.total || page.items.length === 0) break;
  }
  return out; // ponytail: stops at `cap` rows; a server-side join is the upgrade if files grow past it
}

/** All invoices of a file, every page. */
export function useAllFileInvoices(fileId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: ["invoices", "all", fileId],
    queryFn: ({ signal }) => fetchAll<InvoiceSummary>(`/invoices?file_id=${encodeURIComponent(fileId!)}`, signal),
    enabled: enabled && !!fileId,
  });
}

/** Invoices made from one file. Spreadsheets have no document rows, so this is how their invoices are reached. */
export function useFileInvoices(fileId: string, enabled: boolean) {
  return useQuery({
    queryKey: ["invoices", { file_id: fileId }],
    queryFn: ({ signal }) => api.get<InvoiceList>(`/invoices?file_id=${encodeURIComponent(fileId)}&limit=100`, { signal }),
    enabled,
  });
}
