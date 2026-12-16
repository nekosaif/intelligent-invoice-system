"use client";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { TriangleAlert } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { api, ApiError, apiUrl } from "@/lib/api";
import { errorMessage } from "@/lib/errors";
import { withEarlierRuns } from "@/lib/queries";
import { formatRanges, parseRanges, validateSegments, type Segment } from "@/lib/segments";
import type { FileDetail, InvoiceSummary } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { closeOnBackdrop } from "./ui/kit";
import { Label } from "./ui/label";
import { PagesDialog } from "./pages-dialog";

/** Pages that start a document (page 1 always does) ↔ ranges. */
const toStarts = (segs: Segment[]) => new Set(segs.map(([a]) => a).filter((a) => a > 1));
function toSegments(starts: Set<number>, pages: number): Segment[] {
  const s = [1, ...[...starts].filter((p) => p > 1 && p <= pages).sort((a, b) => a - b)];
  return s.map((a, i) => [a, (s[i + 1] ?? pages + 1) - 1]);
}

interface Props {
  file: FileDetail; open: boolean; onClose: () => void; onSaved?: () => void;
  /** Open with this page in view (from a review screen's "Check the split"). */
  startAt?: number | null;
  /** The file's invoices, to say which reviewed work a change would discard. */
  invoices?: InvoiceSummary[];
}

/**
 * Fix page ranges by looking at the pages (Fable M5): the file's pages in order, a divider where a document
 * starts. Clicking the gap between two pages adds or removes a divider. Uncertain splits are marked and can be
 * stepped through. The text box stays as "Edit as text". Native <dialog>: focus trap and Escape come free.
 */
export function SegmentsDialog({ file, open, onClose, onSaved, startAt, invoices }: Props) {
  const ref = useRef<HTMLDialogElement>(null);
  const strip = useRef<HTMLDivElement>(null);
  const id = useId();
  const pages = file.page_count ?? 0;
  const currentKey = formatRanges(file.documents.map((d) => [d.page_from, d.page_to]));
  const [starts, setStarts] = useState(() => toStarts(file.documents.map((d) => [d.page_from, d.page_to])));
  const [text, setText] = useState(currentKey);
  const [ack, setAck] = useState(false);
  const qc = useQueryClient();

  const save = useMutation({
    mutationFn: (segments: Segment[]) => api.put<FileDetail>(`/files/${encodeURIComponent(file.id)}/segments`, { segments }),
    onSuccess: (detail) => {
      qc.setQueryData<FileDetail>(["file", file.id], (old) => withEarlierRuns(detail, old));
      void qc.invalidateQueries({ queryKey: ["files"] });
      void qc.invalidateQueries({ queryKey: ["invoices"] });
      onClose();
      onSaved?.();
    },
  });
  const { reset } = save;
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) {
      d.showModal?.();
      const at = startAt ?? file.documents.find((x) => x.uncertain_split)?.page_from;
      if (at) requestAnimationFrame(() => strip.current?.querySelector(`[data-page="${at}"]`)?.scrollIntoView?.({ block: "center" }));
    }
    if (!open && d.open) d.close();
  }, [open, startAt, file.documents]);
  // a fresh start each time it opens, from the ranges as saved
  const [openedFor, setOpenedFor] = useState<string | null>(null);
  const openKey = open ? currentKey : null;
  if (openKey !== openedFor) {
    setOpenedFor(openKey);
    if (openKey !== null) {
      const p = parseRanges(openKey);
      if ("segments" in p) setStarts(toStarts(p.segments));
      setText(openKey); setAck(false); reset();
    }
  }

  const segments = toSegments(starts, pages);
  const problem = validateSegments(segments, pages);
  const uncertain = file.documents.filter((x) => x.uncertain_split).map((x) => x.page_from).filter((p) => p > 1);
  // apply_segments: a document whose range changes is deleted with its invoice; the new one is extracted again
  const keep = new Set(segments.map(([a, b]) => `${a}-${b}`));
  const lost = file.documents.map((d, i) => ({ d, n: i + 1 })).filter(({ d }) => !keep.has(`${d.page_from}-${d.page_to}`));
  const byId = new Map((invoices ?? []).map((x) => [x.id, x]));
  const reviewed = lost.filter(({ d }) => { const x = d.invoice_id ? byId.get(d.invoice_id) : undefined; return x && (x.review_status === "approved" || x.review_status === "rejected"); });
  const changed = formatRanges(segments) !== currentKey;
  // without the invoice list we cannot tell whether a changed document was reviewed: wait for it, never guess
  const unknown = lost.some(({ d }) => d.invoice_id) && invoices === undefined;
  const serverError = save.error instanceof ApiError ? errorMessage(save.error.code) : save.error ? errorMessage("network") : null;

  function toggle(page: number) {
    const next = new Set(starts);
    if (next.has(page)) next.delete(page); else next.add(page);
    setStarts(next);
    setText(formatRanges(toSegments(next, pages)));
  }
  function fromText(v: string) {
    setText(v);
    const p = parseRanges(v);
    if ("segments" in p && !validateSegments(p.segments, pages)) setStarts(toStarts(p.segments));
  }
  function nextUncertain() {
    const box = strip.current;
    if (!box || !uncertain.length) return;
    const els = uncertain.map((p) => box.querySelector<HTMLElement>(`[data-page="${p}"]`)).filter((e): e is HTMLElement => !!e);
    const focused = els.findIndex((e) => e.contains(document.activeElement));
    const target = els[(focused + 1) % els.length];
    target?.scrollIntoView?.({ block: "center" });
    target?.querySelector<HTMLButtonElement>("button")?.focus();
  }

  // Windowing: which pages are within a screen of the visible part of the strip.
  const [near, setNear] = useState<Set<number>>(() => new Set());
  useEffect(() => {
    const root = strip.current;
    if (!open || !root || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver((entries) => setNear((prev) => {
      const next = new Set(prev);
      for (const e of entries) { const p = Number((e.target as HTMLElement).dataset.page); if (e.isIntersecting) next.add(p); else next.delete(p); }
      return next;
    }), { root, rootMargin: "300px 0px" });
    root.querySelectorAll("li[data-page]").forEach((li) => io.observe(li));
    return () => io.disconnect();
  }, [open, pages]);

  const [large, setLarge] = useState<number | null>(null);
  const docOf = (p: number) => segments.findIndex(([a, b]) => p >= a && p <= b) + 1;
  return (
    // the page dialog opened from a thumbnail sits inside this one in the React tree, and React passes its "close"
    // up the tree: only this dialog's own close may close it
    <dialog ref={ref} onClose={(e) => { if (e.target === e.currentTarget) onClose(); }} onClick={closeOnBackdrop(onClose)} aria-labelledby={`${id}-t`}
      className="m-auto h-[min(48rem,calc(100dvh-2rem))] w-[min(64rem,calc(100vw-2rem))] max-w-none rounded-xl border border-rule bg-sheet p-0 text-ink shadow-lg">
      <form method="dialog" onSubmit={(e) => { e.preventDefault(); if (!problem && !unknown && (!reviewed.length || ack)) save.mutate(segments); }} className="flex h-full flex-col">
        <div className="flex flex-wrap items-start gap-3 border-b border-rule px-5 py-4">
          <div className="min-w-0 flex-1 basis-80">
            <h2 id={`${id}-t`} className="text-base font-medium">Fix page ranges</h2>
            <p className="mt-1 text-meta text-ink-2">Click the gap between two pages to start a new document there, or click a divider to join the pages.</p>
          </div>
          {uncertain.length > 0 && <Button size="sm" onClick={nextUncertain}><TriangleAlert aria-hidden strokeWidth={1.5} />Next uncertain split</Button>}
        </div>

        <div ref={strip} role="group" aria-label="Pages of the file" className="min-h-0 flex-1 overflow-auto bg-shade px-5 py-4">
          <ol className="flex flex-wrap items-stretch gap-y-4">
            {Array.from({ length: pages }, (_, i) => i + 1).map((p) => {
              const start = p === 1 || starts.has(p);
              const unsure = uncertain.includes(p);
              return (
                <li key={p} data-page={p} className="flex items-stretch [contain-intrinsic-size:auto_7.25rem_auto_9.5rem] [content-visibility:auto]">
                  {p > 1 && (
                    <button type="button" onClick={() => toggle(p)} aria-pressed={starts.has(p)}
                      aria-label={starts.has(p) ? `Join page ${p} to the document before it` : `Start a new document at page ${p}`}
                      title={unsure ? "The split here is uncertain" : undefined}
                      className={cn("group mx-0.5 flex w-4 justify-center rounded-sm focus-visible:outline-2 focus-visible:outline-ledger", !starts.has(p) && "hover:bg-ledger-soft")}>
                      <span aria-hidden className={cn(starts.has(p) ? "w-[3px] rounded-full bg-ledger" : "w-px bg-transparent group-hover:bg-ledger/50", unsure && "bg-caution")} />
                    </button>
                  )}
                  <figure className="flex w-24 flex-col items-center gap-1">
                    {/* the thumbnail opens the page large, with zoom, to read where a document starts (UI milestone I4) */}
                    <button type="button" onClick={() => setLarge(p)} aria-label={`Open page ${p} large`}
                      className={cn("block h-32 w-24 overflow-hidden rounded-[3px] border bg-sheet hover:border-ledger focus-visible:outline-2 focus-visible:outline-ledger", unsure ? "border-caution" : "border-rule-strong")}>
                      {/* the stored page images, scaled down, only for pages near the view: a 1,000-page file loads a few dozen */}
                      {near.has(p) && (
                        // eslint-disable-next-line @next/next/no-img-element
                        <img src={apiUrl(`/files/${encodeURIComponent(file.id)}/pages/${p}/image`)} alt="" decoding="async" className="h-full w-full object-contain" />
                      )}
                    </button>
                    <figcaption className="text-key text-ink-3">
                      {p}{start && <span className="ml-1 font-medium text-ink">Doc {docOf(p)}</span>}
                    </figcaption>
                  </figure>
                </li>
              );
            })}
          </ol>
        </div>

        <div className="flex flex-col gap-3 border-t border-rule px-5 py-4">
          <details className="text-meta">
            <summary className="cursor-pointer text-ink-2 hover:text-ink">Edit as text</summary>
            <div className="mt-2 flex flex-col gap-1.5">
              <Label htmlFor={`${id}-r`}>Page ranges</Label>
              <Input id={`${id}-r`} value={text} onChange={(e) => fromText(e.target.value)} aria-describedby={`${id}-h`} autoComplete="off" spellCheck={false} />
              <p id={`${id}-h`} className="text-xs text-ink-3">One range per document, separated by commas, for example 1-2, 3, 4-7</p>
            </div>
          </details>
          <div aria-live="polite" className="text-meta">
            {problem ? <p className="text-alert">{problem}</p>
              : <p className="text-ink-2">{segments.length} {segments.length === 1 ? "document" : "documents"}{changed && lost.length > 0 && `. Read again: ${lost.map(({ n, d }) => `document ${n} (${d.page_from === d.page_to ? `page ${d.page_from}` : `pages ${d.page_from}–${d.page_to}`})`).join(", ")}, and any new ranges.`}</p>}
            {changed && lost.length > 0 && (
              <p className="mt-1 text-ink-2">A document whose range changes is deleted with its invoice, so its corrections and its approval or rejection are discarded. Documents that keep their range keep everything.</p>
            )}
            {reviewed.length > 0 && (
              <label className="mt-2 flex items-start gap-2 text-caution">
                <input type="checkbox" checked={ack} onChange={(e) => setAck(e.target.checked)} className="mt-0.5 accent-ledger" />
                <span>{reviewed.length === 1 ? "1 changed document has" : `${reviewed.length} changed documents have`} a reviewed invoice ({reviewed.map(({ d }) => byId.get(d.invoice_id!)?.invoice_number ?? "no number").join(", ")}). Discard that review and read again.</span>
              </label>
            )}
            {changed && unknown && <p className="mt-1 text-ink-3">Checking which of these documents were already reviewed.</p>}
            {serverError && <p role="alert" className="mt-1 text-alert">{serverError}</p>}
          </div>
          <div className="flex justify-end gap-2">
            <Button onClick={onClose}>Cancel</Button>
            <Button type="submit" variant="primary" disabled={!!problem || save.isPending || !changed || unknown || (reviewed.length > 0 && !ack)}>
              {save.isPending ? "Saving" : "Save page ranges"}
            </Button>
          </div>
        </div>
      </form>
      {large !== null && (
        <PagesDialog fileId={file.id} from={1} to={pages} start={large} title={`Page ${large} of ${pages}`} onClose={() => setLarge(null)} />
      )}
    </dialog>
  );
}
