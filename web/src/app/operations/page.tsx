"use client";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { LoadFailed, SkeletonRows } from "@/components/ui/kit";
import { ApiError } from "@/lib/api";
import { errorMessage } from "@/lib/errors";
import { DOC_STATUS_LABELS, fieldPathLabel, STAGE_LABELS } from "@/lib/labels";
import { useStats } from "@/lib/queries";
import type { DocStatus, Stats } from "@/lib/types";
import { cn, fmtAge, fmtDuration, fmtInt, fmtTime, fmtUsd } from "@/lib/utils";

const pct = (r: number) => `${(r * 100).toFixed(1)}%`;
const STAGE_ORDER = Object.keys(STAGE_LABELS);

export default function OperationsPage() {
  const stats = useStats();
  const d = stats.data;
  return (
    <div className="flex flex-col gap-6">
      <title>Operations – Docintel</title>
      <header className="flex flex-wrap items-baseline gap-3">
        <h1 className="text-xl font-medium">Operations</h1>
        <span className="text-ink-3">Every file processed so far{stats.dataUpdatedAt ? `, as of ${fmtTime(new Date(stats.dataUpdatedAt).toISOString())}` : ""}</span>
        <Button size="sm" className="ml-auto" disabled={stats.isFetching} onClick={() => void stats.refetch()}>{stats.isFetching ? "Refreshing" : "Refresh"}</Button>
      </header>
      {stats.isPending ? <SkeletonRows label="Loading figures" cols={3} />
        : !d ? <LoadFailed message={errorMessage(stats.error instanceof ApiError ? stats.error.code : "network")} onRetry={() => void stats.refetch()} retrying={stats.isFetching} />
        : <Figures d={d} />}
    </div>
  );
}

function Figures({ d }: { d: Stats }) {
  const none = d.straight_through_rate === 0 && d.review_rate === 0; // the shares sum to 1 once there is one invoice
  const stages = Object.entries(d.stage_latency_ms).sort(([a], [b]) => rank(a) - rank(b));
  const corrections = Object.entries(d.corrections_by_field).sort(([, a], [, b]) => b - a);
  const docs = Object.entries(d.documents_by_status);
  const docTotal = docs.reduce((n, [, c]) => n + c, 0);
  const failures = Object.entries(d.failures_by_code ?? {}).sort(([, a], [, b]) => b - a);
  const backlog = d.review_backlog;
  return (
    <>
      {/* the screen's one focal point: the figures a team lead looks for first, plain, no decoration */}
      <dl aria-label="Key figures" className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-rule bg-rule md:grid-cols-3 xl:grid-cols-5">
        {backlog && (
          <Figure label="Waiting for review" value={fmtInt(backlog.count)}
            caption={backlog.count ? <>oldest {backlog.oldest_created_at ? fmtAge(backlog.oldest_created_at) : "unknown"}, <Link href="/review" className="text-ledger underline underline-offset-2 hover:text-ledger-deep">open the queue</Link></> : "nothing waiting"} />
        )}
        <Figure label="Straight-through" value={none ? "No invoices yet" : pct(d.straight_through_rate)} caption="approved with no person involved" />
        <Figure label="Went to review" value={none ? "No invoices yet" : pct(d.review_rate)} caption={d.invoices_total !== undefined ? `of ${fmtInt(d.invoices_total)} invoices` : undefined} />
        <Figure label="Documents" value={fmtInt(docTotal)} caption={docs.length ? undefined : "none yet"} />
        <Figure label="Cost per document" value={d.cost_usd_per_document === null ? "Not recorded" : fmtUsd(d.cost_usd_per_document)}
          caption={d.cost_usd_per_document === null ? "local models record no cost" : d.cost_usd_total ? `${fmtUsd(d.cost_usd_total)} in all, model spend` : "model spend"} />
      </dl>

      <div className="grid items-start gap-6 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <div className="flex flex-col gap-6">
          <Table title="Documents by status" cols={["Documents"]} empty={!docs.length && "No documents yet."}>
            {docs.map(([s, n]) => <Row key={s} label={DOC_STATUS_LABELS[s as DocStatus] ?? s} cells={[fmtInt(n)]} />)}
            {docs.length > 1 && <Row label="All documents" cells={[fmtInt(docTotal)]} total />}
          </Table>
          {d.failures_by_code && (
            <Table title="Why documents failed" cols={["Documents"]} empty={!failures.length && "No document has failed."}
              note={failures.length > 0 && (
                <span className="text-ink-3">See <Link href="/files?status=failed" className="text-ledger underline underline-offset-2 hover:text-ledger-deep">failed</Link>{" "}
                  and <Link href="/files?status=rejected" className="text-ledger underline underline-offset-2 hover:text-ledger-deep">rejected</Link> files</span>
              )}>
              {failures.map(([code, n]) => <Row key={code} label={failureLabel(code)} cells={[fmtInt(n)]} />)}
            </Table>
          )}
          <Table title="Corrections by field" cols={d.invoices_total ? ["Corrections", "Of invoices"] : ["Corrections"]} empty={!corrections.length && "No corrections yet."}>
            {corrections.map(([f, n]) => <Row key={f} label={fieldPathLabel(f)} cells={d.invoices_total ? [fmtInt(n), pct(n / d.invoices_total)] : [fmtInt(n)]} />)}
          </Table>
        </div>
        <Table title="Time per stage" cols={["Typical (p50)", "Slow (p95)"]} empty={!stages.length && "No finished stages yet."}>
          {stages.map(([s, { p50, p95 }]) => <Row key={s} label={STAGE_LABELS[s as keyof typeof STAGE_LABELS] ?? s} cells={[fmtDuration(Math.round(p50)), fmtDuration(Math.round(p95))]} />)}
        </Table>
      </div>
    </>
  );
}

// failures_by_code holds document codes and file-level ones (a rejected file's reason, e.g. "corrupt")
const failureLabel = (code: string) => FAILURE_LABELS[code] ?? `${code[0]!.toUpperCase()}${code.slice(1).replaceAll("_", " ")}`;
const FAILURE_LABELS: Record<string, string> = {
  corrupt: "Unreadable file", encrypted: "Password-protected file", unsupported_type: "Unsupported file type", too_large: "File over the size limit",
  too_many_pages: "Too many pages", empty: "Empty file", zip_bomb: "Workbook far too large unpacked", macro_enabled: "Workbook with macros",
  pixel_bomb: "Image resolution too high", page_failed: "A page could not be read",
  llm_refused: "The model declined to read it", llm_timeout: "Extraction took too long", llm_invalid_output: "Extraction returned unusable data",
  llm_bad_request: "The extraction request was refused", llm_batch_error: "The extraction batch failed", llm_no_credentials: "Cloud model not configured", llm_auth: "Cloud API key rejected", ocr_unavailable: "The page reader was unavailable",
  parser_overloaded: "The file reader was overloaded",
};

const rank = (stage: string) => { const i = STAGE_ORDER.indexOf(stage); return i === -1 ? STAGE_ORDER.length : i; };

function Figure({ label, value, caption }: { label: string; value: string; caption?: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-1 bg-sheet px-4 py-3">
      <dt className="text-meta text-ink-3">{label}</dt>
      <dd className="text-2xl font-medium tabular-nums text-ink">{value}</dd>
      {caption && <dd className="text-xs text-ink-3">{caption}</dd>}
    </div>
  );
}

function Table({ title, cols, empty, note, children }: { title: string; cols: string[]; empty?: string | false; note?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section aria-label={title} className="flex flex-col gap-2">
      <div className="flex items-baseline gap-3"><h2 className="text-section font-medium">{title}</h2>{note && <span className="ml-auto text-meta">{note}</span>}</div>
      <div className="overflow-x-auto rounded-lg border border-rule bg-sheet">
        {empty ? <p className="px-3 py-4 text-ink-2">{empty}</p> : (
          <table className="ledger w-full border-collapse text-left">
            <thead className="text-meta text-ink-3">
              <tr>
                <th scope="col" className="h-9 px-3 font-medium"><span className="sr-only">{title}</span></th>
                {cols.map((c) => <th key={c} scope="col" className="w-36 px-3 text-right font-medium">{c}</th>)}
              </tr>
            </thead>
            <tbody>{children}</tbody>
          </table>
        )}
      </div>
    </section>
  );
}

function Row({ label, hint, cells, total }: { label: string; hint?: string; cells: string[]; total?: boolean }) {
  return (
    <tr className={cn(total && "font-medium [&>*]:border-t-[3px] [&>*]:border-double [&>*]:border-rule-strong")}>
      <th scope="row" className="px-3 py-2 text-left font-normal">
        {label}{hint && <span className="ml-2 text-meta text-ink-3">{hint}</span>}
      </th>
      {cells.map((c, i) => <td key={i} className={cn("whitespace-nowrap px-3 py-2 text-right", total && "font-medium")}>{c}</td>)}
    </tr>
  );
}
