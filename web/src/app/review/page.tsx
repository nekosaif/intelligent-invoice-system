"use client";
import { useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { queueHref } from "@/components/review-screen";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { LoadFailed, Select, SkeletonRows } from "@/components/ui/kit";
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api";
import { downloadCsv, toCsv } from "@/lib/csv";
import { errorMessage } from "@/lib/errors";
import { ISSUE_LABELS, issueCounts } from "@/lib/issues";
import { fmtMoney } from "@/lib/money";
import { fetchAll, QUEUE_QS, useInvoiceList } from "@/lib/queries";
import type { FileSummary } from "@/lib/types";
import { cn, fmtAge, fmtDate, fmtInt } from "@/lib/utils";

const PAGE = 50;
const KEYS = ["file_id", "supplier", "date_from", "date_to", "issue_code"] as const;
type Filters = Partial<Record<(typeof KEYS)[number], string>>;

/** The query string of a queue: awaiting a decision, in queue order, plus the chosen filters. */
const queueQs = (f: Filters) => { const q = new URLSearchParams(QUEUE_QS); for (const k of KEYS) if (f[k]) q.set(k, f[k]); return q.toString(); };

/** Everything waiting for a person, oldest first (contracts §9 ordering), with the way into it one by one. */
export default function ReviewQueuePage() {
  const sp = useSearchParams();
  const [filters, setFilters] = useState<Filters>(() => Object.fromEntries(KEYS.map((k) => [k, sp?.get(k) ?? ""]).filter(([, v]) => v)));
  const [supplier, setSupplier] = useState(filters.supplier ?? "");
  const [offset, setOffset] = useState(0);
  const qs = queueQs(filters);
  const list = useInvoiceList(qs, PAGE, offset);
  const files = useQuery({ queryKey: ["files", "all"], queryFn: ({ signal }) => fetchAll<FileSummary>("/files", signal), staleTime: 60_000 });
  const fileName = new Map((files.data ?? []).map((f) => [f.id, f.original_name]));

  useEffect(() => { window.history.replaceState(window.history.state, "", `?${qs}`); }, [qs]);
  const set = (k: keyof Filters, v: string) => { setOffset(0); setFilters((f) => { const n = { ...f }; if (v) n[k] = v; else delete n[k]; return n; }); };

  const d = list.data;
  const rows = d?.items ?? [];
  function csv() {
    downloadCsv("review-queue.csv", toCsv(
      ["Invoice number", "Supplier", "Invoice date", "Currency", "Total", "File", "Errors", "Warnings", "Received"],
      rows.map((r) => [r.invoice_number, r.supplier_name, r.invoice_date, r.currency, r.total, fileName.get(r.file_id) ?? r.file_id, r.issue_counts.error, r.issue_counts.warning, r.created_at]),
    ));
  }

  return (
    <div className="flex flex-col gap-5">
      <title>Review queue – Docintel</title>
      <header className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h1 className="text-xl font-medium">Review queue</h1>
        {d && <span className="text-ink-3">{d.total === 0 ? "Nothing waiting" : `${fmtInt(d.total)} waiting, open problems first, then oldest`}</span>}
        {d && rows.length > 0 && (
          <div className="ml-auto flex gap-2">
            <Button onClick={csv}><Download aria-hidden strokeWidth={1.5} />Download CSV</Button>
            <Link href={queueHref(rows[0]!.id, { qs, pos: offset })} className="inline-flex h-8 items-center rounded-md bg-ledger px-3 text-sm font-medium text-white hover:bg-ledger-deep focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ledger">
              Start reviewing
            </Link>
          </div>
        )}
      </header>

      <form role="search" aria-label="Filter the queue" onSubmit={(e) => { e.preventDefault(); set("supplier", supplier.trim()); }}
        className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)_10rem_10rem_minmax(0,1fr)]">
        <div className="flex flex-col gap-1">
          <Label htmlFor="q-file">File</Label>
          <Select id="q-file" value={filters.file_id ?? ""} onChange={(e) => set("file_id", e.target.value)}>
            <option value="">All files</option>
            {(files.data ?? []).filter((f) => f.status === "completed" || f.status === "completed_with_errors" || f.id === filters.file_id).map((f) => <option key={f.id} value={f.id}>{f.original_name}</option>)}
          </Select>
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="q-supplier">Supplier</Label>
          <Input id="q-supplier" value={supplier} onChange={(e) => setSupplier(e.target.value)} onBlur={() => set("supplier", supplier.trim())} placeholder="Any supplier" />
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="q-from">Invoice date from</Label>
          <Input id="q-from" type="date" value={filters.date_from ?? ""} onChange={(e) => set("date_from", e.target.value)} />
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="q-to">Invoice date to</Label>
          <Input id="q-to" type="date" value={filters.date_to ?? ""} onChange={(e) => set("date_to", e.target.value)} />
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="q-issue">Problem</Label>
          <Select id="q-issue" value={filters.issue_code ?? ""} onChange={(e) => set("issue_code", e.target.value)}>
            <option value="">Any problem</option>
            {Object.entries(ISSUE_LABELS).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
          </Select>
        </div>
      </form>

      {list.isPending ? <SkeletonRows label="Loading the queue" cols={6} />
        : !d ? <LoadFailed message={errorMessage(list.error instanceof ApiError ? list.error.code : "network")} onRetry={() => void list.refetch()} retrying={list.isFetching} />
        : rows.length === 0 ? (
          <p className="rounded-lg border border-rule bg-sheet px-4 py-6 text-ink-2">
            {Object.keys(filters).length ? "Nothing waiting matches these filters." : "Nothing is waiting for review. New invoices land here when a check needs a person."}
          </p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-rule bg-sheet">
            <table className="ledger w-full border-collapse text-left">
              <thead className="text-meta text-ink-3">
                <tr>
                  <th scope="col" className="h-9 px-3 font-medium">Invoice</th>
                  <th scope="col" className="px-3 font-medium">Supplier</th>
                  <th scope="col" className="px-3 text-right font-medium">Total</th>
                  <th scope="col" className="px-3 font-medium">File</th>
                  <th scope="col" className="px-3 font-medium">Issues</th>
                  <th scope="col" className="px-3 font-medium">Waiting</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r, i) => (
                  <tr key={r.id}>
                    <td className="whitespace-nowrap px-3 py-2.5">
                      <Link href={queueHref(r.id, { qs, pos: offset + i })} className={cn("font-medium underline-offset-2 hover:underline focus-visible:underline", r.invoice_number ? "text-ink" : "text-ink-2")}>
                        {r.invoice_number ?? "No invoice number"}
                      </Link>
                      {r.invoice_date && <div className="text-xs text-ink-3">{fmtDate(r.invoice_date)}</div>}
                      {/* on a phone the Issues column is off-screen in the scroller: repeat it here */}
                      <div className={cn("text-xs sm:hidden", r.issue_counts.error ? "text-alert" : r.issue_counts.warning ? "text-caution" : "text-ink-3")}>{issueCounts(r.issue_counts)}</div>
                    </td>
                    <td className="max-w-[16rem] truncate px-3 py-2.5 text-ink-2" title={r.supplier_name ?? undefined}>{r.supplier_name ?? <span className="text-ink-3">Unknown</span>}</td>
                    <td className="whitespace-nowrap px-3 py-2.5 text-right">{r.total !== null && <><span className="text-ink-3">{r.currency}</span> {fmtMoney(r.total)}</>}</td>
                    <td className="max-w-[14rem] truncate px-3 py-2.5 text-meta text-ink-2" title={fileName.get(r.file_id)}>
                      <Link href={`/files/${encodeURIComponent(r.file_id)}`} className="underline-offset-2 hover:underline">{fileName.get(r.file_id) ?? "Open file"}</Link>
                    </td>
                    <td className={cn("whitespace-nowrap px-3 py-2.5 text-meta", r.issue_counts.error ? "text-alert" : r.issue_counts.warning ? "text-caution" : "text-ink-2")}>{issueCounts(r.issue_counts)}</td>
                    <td className="whitespace-nowrap px-3 py-2.5 text-meta text-ink-2">{fmtAge(r.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

      {d && d.total > PAGE && (
        <nav aria-label="Pages" className="flex items-center justify-end gap-3 text-meta text-ink-2">
          <span>{fmtInt(offset + 1)}–{fmtInt(Math.min(offset + PAGE, d.total))} of {fmtInt(d.total)}</span>
          <Button size="sm" disabled={offset === 0} onClick={() => setOffset(offset - PAGE)}>Previous</Button>
          <Button size="sm" disabled={offset + PAGE >= d.total} onClick={() => setOffset(offset + PAGE)}>Next</Button>
        </nav>
      )}
    </div>
  );
}
