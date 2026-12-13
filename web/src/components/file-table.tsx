"use client";
import Link from "next/link";
import { useEffect, useRef } from "react";
import type { FileSummary } from "@/lib/types";
import { errorMessage } from "@/lib/errors";
import { isInFlight, stageLabel } from "@/lib/labels";
import { eta } from "@/lib/progress";
import { queueListHref } from "@/lib/queries";
import { shortcutAllowed } from "@/lib/shortcuts";
import { cn, fmtBytes, fmtDateTime, fmtInt, KIND_LABELS } from "@/lib/utils";
import { FileStatusStamp } from "./stamp";
import { Button } from "./ui/button";

type Required = "id" | "original_name" | "status" | "page_count" | "pages_done" | "current_stage" | "error_code";
export type FileRow = Pick<FileSummary, Required> & Partial<Omit<FileSummary, Required>>;

interface Props {
  files: FileRow[];
  /** Shown on failed and completed-with-errors rows when set. */
  onReprocess?: (id: string) => void;
  reprocessing?: string | null;
}

const plural = (n: number, one: string, many = `${one}s`) => `${fmtInt(n)} ${n === 1 ? one : many}`;

export function FileTable({ files, onReprocess, reprocessing }: Props) {
  const body = useRef<HTMLTableSectionElement>(null);

  // j / k walk the rows, Enter opens (links do that natively).
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      const key = e.key.toLowerCase();
      if ((key !== "j" && key !== "k") || !shortcutAllowed(e)) return;
      const links = Array.from(body.current?.querySelectorAll<HTMLAnchorElement>("a[data-row]") ?? []);
      if (!links.length) return;
      const i = links.indexOf(document.activeElement as HTMLAnchorElement);
      const next = key === "j" ? Math.min(i + 1, links.length - 1) : Math.max(i - 1, 0);
      links[i === -1 ? 0 : next]?.focus();
      e.preventDefault();
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  const canReprocess = (f: FileRow) => !!onReprocess && (f.status === "failed" || f.status === "completed_with_errors");
  return (
    <table className="ledger w-full border-collapse text-left">
      <thead className="text-meta text-ink-3">
        <tr>
          <th scope="col" className="h-9 px-3 font-medium">File</th>
          <th scope="col" className="px-3 font-medium">Status</th>
          <th scope="col" className="w-40 px-3 font-medium">Progress</th>
          <th scope="col" className="px-3 text-right font-medium">Pages</th>
          <th scope="col" className="px-3 font-medium">Received</th>
          <th scope="col" className="w-28 px-3"><span className="sr-only">Actions</span></th>
        </tr>
      </thead>
      <tbody ref={body}>
        {files.map((f) => {
          const c = f.invoice_counts;
          return (
            <tr key={f.id} className="align-top">
              <td className="min-w-48 max-w-0 px-3 py-2.5 lg:w-1/2">
                <Link data-row href={`/files/${encodeURIComponent(f.id)}`} className="block truncate font-medium text-ink underline-offset-2 hover:underline focus-visible:underline" title={f.original_name}>
                  {f.original_name}
                </Link>
                {/* the note sits under the name, so the table keeps its columns at 1024 */}
                <div className="text-meta leading-5">
                  {f.status === "completed_with_errors" && !f.error_code && <p className="text-caution">Some documents failed. Open the file to see which.</p>}
                  {f.error_code && <p className={cn(f.status === "completed_with_errors" ? "text-caution" : "text-alert")}>{errorMessage(f.error_code)}</p>}
                  {f.duplicate_of && (
                    <p className="text-ink-2">Duplicate of an earlier upload. <Link href={`/files/${encodeURIComponent(f.duplicate_of)}`} className="underline underline-offset-2">Open original</Link></p>
                  )}
                  {c && c.total > 0 && (
                    <p className="text-ink-2">
                      {plural(c.total, "invoice")}
                      {c.needs_review > 0 && <>, <Link href={queueListHref(f.id)} className="text-ledger underline underline-offset-2 hover:text-ledger-deep">{fmtInt(c.needs_review)} to review</Link></>}
                      {!!f.documents_failed && <span className="text-caution">, {plural(f.documents_failed, "document")} failed</span>}
                    </p>
                  )}
                </div>
                {(f.kind || f.size_bytes !== undefined) && (
                  <div className="mt-0.5 whitespace-nowrap text-xs text-ink-3">
                    {[f.kind && KIND_LABELS[f.kind], f.size_bytes !== undefined && fmtBytes(f.size_bytes)].filter(Boolean).join(", ")}
                  </div>
                )}
              </td>
              <td className="px-3 py-2.5"><FileStatusStamp status={f.status} /></td>
              <td className="px-3 py-2.5"><Progress file={f} /></td>
              <td className="px-3 py-2.5 text-right text-ink-2">{f.page_count === null ? "" : fmtInt(f.page_count)}</td>
              <td className="whitespace-nowrap px-3 py-2.5 text-ink-2">{f.created_at && fmtDateTime(f.created_at)}</td>
              <td className="px-3 py-2.5 text-right">
                {canReprocess(f) && (
                  <Button size="sm" className="-my-0.5" onClick={() => onReprocess!(f.id)} disabled={reprocessing === f.id} aria-label={`Reprocess ${f.original_name}`}>
                    {reprocessing === f.id ? "Sending" : "Reprocess"}
                  </Button>
                )}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function Progress({ file: f }: { file: FileRow }) {
  if (!isInFlight(f.status)) return null;
  const pct = f.page_count ? Math.round((f.pages_done / f.page_count) * 100) : null;
  const left = f.status === "processing" ? eta(f) : null;
  return (
    <div className="flex w-40 flex-col gap-1.5 pt-0.5">
      <div className="flex items-baseline justify-between gap-2 text-meta">
        <span className="truncate text-ink">{f.current_stage ? stageLabel(f.current_stage) : "Waiting to start"}</span>
        {f.page_count !== null && <span className="whitespace-nowrap text-xs text-ink-3">{fmtInt(f.pages_done)} of {fmtInt(f.page_count)}</span>}
      </div>
      <progress
        className="bar"
        aria-label={f.original_name}
        max={100}
        {...(pct === null ? {} : { value: pct, "aria-valuenow": pct, "aria-valuemin": 0, "aria-valuemax": 100 })}
      />
      {left && <span className="text-xs text-ink-3">{left}</span>}
    </div>
  );
}
