"use client";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { useRef, useState } from "react";
import { PagesDialog } from "@/components/pages-dialog";
import { SegmentsDialog } from "@/components/segments-dialog";
import { StageTimeline } from "@/components/stage-timeline";
import { DocStatusStamp, FileStatusStamp, ReviewStatusStamp } from "@/components/stamp";
import { Button } from "@/components/ui/button";
import { closeOnBackdrop, EmptyState, LoadFailed, Notice, SkeletonRows } from "@/components/ui/kit";
import { api, ApiError } from "@/lib/api";
import type { FileDetail, InvoiceSummary } from "@/lib/types";
import { errorMessage } from "@/lib/errors";
import { issueCounts } from "@/lib/issues";
import { isInFlight, stageLabel } from "@/lib/labels";
import { fmtMoney } from "@/lib/money";
import { eta, extractionProgress } from "@/lib/progress";
import { invoicePath, queueListHref, roleAllows, useAllFileInvoices, useFile, useInvoiceList, useMe, withEarlierRuns } from "@/lib/queries";
import { cn, fmtBytes, fmtDateTime, fmtInt, fmtTime, KIND_LABELS } from "@/lib/utils";

const SHEET_PAGE = 50;

export default function FileDetailPage() {
  const { id } = useParams<{ id: string }>();
  const sp = useSearchParams();
  const file = useFile(id);
  const me = useMe();
  const qc = useQueryClient();
  // ?split=7 (from a review screen's "Check the split") opens Fix page ranges at that page
  const splitAt = Number(sp?.get("split")) || null;
  const [fixing, setFixing] = useState(!!splitAt);
  const [rerun, setRerun] = useState(false);
  const [viewing, setViewing] = useState<{ from: number; to: number; title: string } | null>(null);
  const [sheetOffset, setSheetOffset] = useState(0);
  const f = file.data;
  const isSheet = f?.kind === "xlsx" || f?.kind === "xls" || f?.kind === "csv";
  const finished = f?.status === "completed" || f?.status === "completed_with_errors";
  // spreadsheets have no document rows: their invoices are the content, a page at a time
  const sheetInvoices = useInvoiceList(`file_id=${encodeURIComponent(id)}`, SHEET_PAGE, sheetOffset, isSheet && finished);
  // PDF documents show their invoice's number, supplier and review state, joined over every page of invoices
  const docInvoices = useAllFileInvoices(id, !!f && !isSheet && f.documents.some((d) => d.invoice_id));
  const title = useRef<HTMLHeadingElement>(null);
  const reprocess = useMutation({
    mutationFn: (onlyFailed: boolean) => api.post<FileDetail>(`/files/${encodeURIComponent(id)}/reprocess`, { only_failed: onlyFailed }),
    onSuccess: (d) => { qc.setQueryData<FileDetail>(["file", id], (old) => withEarlierRuns(d, old)); void qc.invalidateQueries({ queryKey: ["files"] }); },
  });

  if (file.isPending) return <SkeletonRows label="Loading file" cols={5} pageTitle="File" />;
  const gone = file.error instanceof ApiError && file.error.status === 404;
  if (gone) return <EmptyState title="File not found" href="/files" action="Back to files">It may have been deleted, or the link is wrong.</EmptyState>;
  if (!f) return <><title>File – Docintel</title><LoadFailed message={errorMessage(file.error instanceof ApiError ? file.error.code : "network")} onRetry={() => void file.refetch()} retrying={file.isFetching} /></>;

  const canWrite = roleAllows(me.data?.role, "reviewer");
  const busy = isInFlight(f.status);
  const canSplit = (f.kind === "pdf" || f.kind === "image") && !!f.page_count && f.documents.length > 0;
  const hasFailures = f.status === "failed" || f.status === "completed_with_errors";
  const byId = new Map((docInvoices.data ?? []).map((x) => [x.id, x]));
  const toReview = f.invoice_counts?.needs_review ?? 0;
  const meta = [
    f.kind && KIND_LABELS[f.kind],
    f.page_count !== null && `${fmtInt(f.page_count)} ${f.page_count === 1 ? "page" : "pages"}`,
    fmtBytes(f.size_bytes),
    `received ${fmtDateTime(f.created_at)}`,
    f.run_no > 1 && `run ${f.run_no}`,
  ].filter(Boolean).join(", ");
  // pages first (reading is the quick part), then documents (extraction is the long part)
  const left = f.status === "processing" ? eta(f) ?? extractionProgress(f) : null;

  return (
    <div className="flex flex-col gap-6">
      <title>{`${f.original_name} – Docintel`}</title>
      <div>
        <Link href="/files" className="inline-flex items-center gap-1 text-meta text-ink-2 hover:text-ink">
          <ArrowLeft aria-hidden size={14} strokeWidth={1.5} />Files
        </Link>
        <div className="mt-2 flex flex-wrap items-start gap-x-4 gap-y-3">
          <div className="min-w-0 flex-1 basis-72">
            <div className="flex min-w-0 flex-nowrap items-center gap-3">
              <h1 ref={title} tabIndex={-1} title={f.original_name} className="min-w-0 truncate text-xl font-medium focus:outline-none">{f.original_name}</h1>
              <span className="shrink-0"><FileStatusStamp status={f.status} /></span>
            </div>
            <p className="mt-1 text-meta text-ink-3">{meta}</p>
          </div>
          <div className="flex flex-wrap gap-2">
            {toReview > 0 && (
              <Link href={queueListHref(f.id)}
                className="inline-flex h-8 items-center rounded-md border border-rule-strong bg-sheet px-3 text-sm font-medium text-ink hover:bg-shade focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ledger">
                Review the {fmtInt(toReview)} that need it
              </Link>
            )}
            {/* audit S8: only actions that can apply to this file right now */}
            {canWrite && !busy && (
              <>
                {canSplit && <Button onClick={() => setFixing(true)}>Fix page ranges</Button>}
                {f.status !== "rejected" && <Button disabled={reprocess.isPending} onClick={() => setRerun(true)}>Rerun all</Button>}
                {hasFailures && (
                  <Button variant="primary" disabled={reprocess.isPending} onClick={() => reprocess.mutate(true)}>{reprocess.isPending ? "Sending" : "Reprocess failed"}</Button>
                )}
              </>
            )}
          </div>
        </div>
      </div>

      {file.isError && (
        <LoadFailed message={`Could not refresh: ${errorMessage(file.error instanceof ApiError ? file.error.code : "network")} Showing what was loaded at ${fmtTime(new Date(file.dataUpdatedAt).toISOString())}.`}
          onRetry={() => void file.refetch()} retrying={file.isFetching} />
      )}

      {(f.error_code || reprocess.error || busy || f.duplicate_of) && (
        <div className="flex flex-col gap-1 text-meta">
          {busy && (
            <p className="text-ink-2">
              {f.current_stage ? stageLabel(f.current_stage) : "Waiting to start"}
              {f.page_count !== null && `, ${fmtInt(f.pages_done)} of ${fmtInt(f.page_count)} pages read`}{left && `, ${left}`}.
              {" "}Each document can be reviewed as soon as it is done; its invoice is linked below when it appears.
            </p>
          )}
          {f.error_code && <p className={f.status === "completed_with_errors" ? "text-caution" : "text-alert"}>{errorMessage(f.error_code)}</p>}
          {f.duplicate_of && <p className="text-ink-2">Duplicate of an earlier upload. <Link className="underline underline-offset-2" href={`/files/${encodeURIComponent(f.duplicate_of)}`}>Open original</Link></p>}
          {reprocess.error && <Notice tone="alert">{errorMessage(reprocess.error instanceof ApiError ? reprocess.error.code : "network")}</Notice>}
        </div>
      )}

      <section aria-labelledby="docs" className="flex flex-col gap-2">
        <h2 id="docs" className="text-section font-medium">{isSheet ? "Invoices from this spreadsheet" : "Documents found"}</h2>
        {isSheet && finished ? (
          <SheetInvoices list={sheetInvoices} offset={sheetOffset} onOffset={setSheetOffset} />
        ) : f.documents.length === 0 ? (
          <p className="rounded-lg border border-rule bg-sheet px-3 py-4 text-meta text-ink-3">
            {f.status === "rejected" ? "The file was not opened, so no documents were found."
              : isSheet ? "Spreadsheet rows become invoices directly, so there are no page ranges."
              : busy ? "Documents appear once pages are read and split." : "No documents."}
          </p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-rule bg-sheet">
            <table className="ledger w-full border-collapse text-left text-meta">
              <thead className="text-ink-3">
                <tr>
                  <th scope="col" className="h-9 w-12 px-3 text-right font-medium">No.</th>
                  <th scope="col" className="w-20 px-3 font-medium">Pages</th>
                  <th scope="col" className="px-3 font-medium">Invoice</th>
                  <th scope="col" className="px-3 text-right font-medium">Total</th>
                  <th scope="col" className="px-3 font-medium">Status</th>
                  <th scope="col" className="w-28 px-3"><span className="sr-only">Pages</span></th>
                </tr>
              </thead>
              <tbody>
                {f.documents.map((d, i) => {
                  const invc: InvoiceSummary | undefined = d.invoice_id ? byId.get(d.invoice_id) : undefined;
                  const pages = d.page_from === d.page_to ? `${d.page_from}` : `${d.page_from}–${d.page_to}`;
                  return (
                    <tr key={d.id} className="align-top">
                      <td className="px-3 py-2.5 text-right text-ink-2">{i + 1}</td>
                      <td className="whitespace-nowrap px-3 py-2.5 text-ink">{pages}</td>
                      <td className="px-3 py-2.5">
                        {d.invoice_id ? (
                          <Link href={invoicePath(d.invoice_id)} className={cn("font-medium underline-offset-2 hover:underline", invc?.invoice_number ? "text-ink" : "text-ink-2")}>
                            {invc ? invc.invoice_number ?? "No invoice number" : "Review invoice"}
                          </Link>
                        ) : <span className="text-ink-3">{d.status === "completed" ? "Not an invoice, nothing was extracted" : "No invoice"}</span>}
                        {invc?.supplier_name && <div className="text-xs text-ink-3">{invc.supplier_name}</div>}
                        {d.error_code && <p className="text-alert">{errorMessage(d.error_code)}</p>}
                        {d.uncertain_split && <p className="text-caution">Split point is uncertain. Check where this document starts and ends.</p>}
                      </td>
                      <td className="whitespace-nowrap px-3 py-2.5 text-right">{invc?.total != null && <><span className="text-ink-3">{invc.currency}</span> {fmtMoney(invc.total)}</>}</td>
                      <td className="px-3 py-2.5">
                        {invc ? <ReviewStatusStamp status={invc.review_status} /> : <DocStatusStamp status={d.status} />}
                        {invc?.needs_review && <div className={cn("mt-1 text-xs", invc.issue_counts.error ? "text-alert" : "text-caution")}>{issueCounts(invc.issue_counts)}</div>}
                      </td>
                      <td className="px-3 py-2.5 text-right">
                        <Button size="sm" variant="ghost" aria-label={`View pages of document ${i + 1}`}
                          onClick={() => setViewing({ from: d.page_from, to: d.page_to, title: `Document ${i + 1}, ${d.page_from === d.page_to ? "page" : "pages"} ${pages}` })}>
                          View pages
                        </Button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section aria-labelledby="stages" className="flex flex-col gap-2">
        <h2 id="stages" className="text-section font-medium">Processing</h2>
        <StageTimeline stages={f.stages} documents={f.documents} runNo={f.run_no} kind={f.kind} />
      </section>

      {canSplit && <SegmentsDialog file={f} open={fixing} startAt={splitAt} invoices={docInvoices.data} onClose={() => setFixing(false)} onSaved={() => title.current?.focus()} />}
      {rerun && <RerunDialog file={f} onClose={() => setRerun(false)} onConfirm={() => { setRerun(false); reprocess.mutate(false); }} />}
      {viewing && <PagesDialog fileId={f.id} {...viewing} onClose={() => setViewing(null)} />}
    </div>
  );
}

function SheetInvoices({ list, offset, onOffset }: { list: ReturnType<typeof useInvoiceList>; offset: number; onOffset: (n: number) => void }) {
  if (list.isPending) return <SkeletonRows label="Loading invoices" cols={4} />;
  if (!list.data) return <LoadFailed message={errorMessage(list.error instanceof ApiError ? list.error.code : "network")} onRetry={() => void list.refetch()} retrying={list.isFetching} />;
  const { items, total } = list.data;
  if (!items.length) return <p className="rounded-lg border border-rule bg-sheet px-3 py-4 text-meta text-ink-3">No rows became invoices.</p>;
  return (
    <>
      <div className="overflow-x-auto rounded-lg border border-rule bg-sheet">
        <table className="ledger w-full border-collapse text-left text-meta">
          <thead className="text-ink-3">
            <tr>
              <th scope="col" className="h-9 px-3 font-medium">Invoice</th>
              <th scope="col" className="px-3 font-medium">Supplier</th>
              <th scope="col" className="w-36 px-3 text-right font-medium">Total</th>
              <th scope="col" className="w-40 px-3 font-medium">Review</th>
            </tr>
          </thead>
          <tbody>
            {items.map((inv) => (
              <tr key={inv.id}>
                <td className="px-3 py-2"><Link href={invoicePath(inv.id)} className={cn("font-medium underline-offset-2 hover:underline", inv.invoice_number ? "text-ink" : "text-ink-2")}>{inv.invoice_number ?? "No number"}</Link></td>
                <td className="px-3 py-2 text-ink-2">{inv.supplier_name ?? ""}</td>
                <td className="px-3 py-2 text-right text-ink">{inv.total === null ? "" : `${inv.currency ?? ""} ${fmtMoney(inv.total)}`}</td>
                <td className="px-3 py-2"><ReviewStatusStamp status={inv.review_status} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <nav aria-label="Invoice pages" className="flex items-center justify-end gap-3 text-meta text-ink-2">
        <span>{fmtInt(offset + 1)}–{fmtInt(offset + items.length)} of {fmtInt(total)}</span>
        {total > SHEET_PAGE && (
          <>
            <Button size="sm" disabled={offset === 0} onClick={() => onOffset(Math.max(0, offset - SHEET_PAGE))}>Previous</Button>
            <Button size="sm" disabled={offset + SHEET_PAGE >= total} onClick={() => onOffset(offset + SHEET_PAGE)}>Next</Button>
          </>
        )}
      </nav>
    </>
  );
}

/** Fable M6: an expensive run says what it costs and what happens to work already done (pipeline/persist.py). */
function RerunDialog({ file, onClose, onConfirm }: { file: FileDetail; onClose: () => void; onConfirm: () => void }) {
  const docs = file.documents.length;
  const approved = file.invoice_counts?.approved;
  const rejected = file.invoice_counts?.rejected;
  return (
    <dialog ref={(d) => { if (d && !d.open) d.showModal?.(); }} onClose={onClose} onClick={closeOnBackdrop(onClose)} aria-labelledby="rerun-h"
      className="m-auto w-[min(30rem,calc(100vw-2rem))] rounded-xl border border-rule bg-sheet p-0 text-ink shadow-lg">
      <div className="flex flex-col gap-3 p-5 text-meta">
        <h2 id="rerun-h" className="text-base font-medium">{docs ? `Extract all ${fmtInt(docs)} ${docs === 1 ? "document" : "documents"} again?` : "Process this file again?"}</h2>
        <p className="text-ink-2">Every document goes through the model again, which takes model time and, with a cloud model, money.</p>
        <p className="text-ink-2">
          Values a person corrected are kept.{approved !== undefined && rejected !== undefined && ` ${fmtInt(approved)} approved and ${fmtInt(rejected)} rejected ${approved + rejected === 1 ? "invoice has a decision" : "invoices have a decision"}.`}
          {" "}A decision stays unless the new reading changes a value; then that invoice goes back to review.
        </p>
        <div className="mt-2 flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={onConfirm}>Extract all again</Button>
        </div>
      </div>
    </dialog>
  );
}
