"use client";
// What polling learns about files over time, kept for the life of the tab: how fast pages are being read
// (for "about 22 min left") and which files finished while the person was looking elsewhere (Fable S8).
import { useSyncExternalStore } from "react";
import { isInFlight } from "./labels";
import type { FileSummary } from "./types";

type Sample = { n: number; t: number };
interface Seen { status: FileSummary["status"]; first: Sample | null; last: Sample | null; docFirst: Sample | null; docLast: Sample | null }
type WithDocs = FileSummary & { documents?: { status: string }[] };
/** Documents whose extraction has ended, either way. */
const docsDone = (docs: { status: string }[]) => docs.filter((d) => d.status === "completed" || d.status === "failed").length;
export interface Finished { id: string; name: string; status: FileSummary["status"]; counts?: FileSummary["invoice_counts"] }

const seen = new Map<string, Seen>();
let finished: Finished[] = [];
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

/** Record a poll. A file seen in flight and now done becomes a "finished" notice. Call from an effect. */
export function observe(files: WithDocs[], now = Date.now()) {
  let changed = false;
  for (const f of files) {
    const prev = seen.get(f.id);
    const flying = isInFlight(f.status);
    const sample = { n: f.pages_done, t: now };
    // after the pages are read, extraction is the long part: measure documents (file detail carries them)
    const docSample = f.documents?.length ? { n: docsDone(f.documents), t: now } : null;
    if (prev && isInFlight(prev.status) && !flying && !finished.some((x) => x.id === f.id)) {
      finished = [...finished, { id: f.id, name: f.original_name, status: f.status, counts: f.invoice_counts }];
      changed = true;
    }
    seen.set(f.id, {
      status: f.status, first: flying ? (prev?.first ?? sample) : null, last: flying ? sample : null,
      docFirst: flying && docSample ? (prev?.docFirst ?? docSample) : null, docLast: flying ? docSample : null,
    });
  }
  if (changed) emit();
}

/** Pages a minute since this tab first saw the file reading, or null until there is enough to say. */
const rate = (a: Sample | null | undefined, b: Sample | null | undefined) => {
  if (!a || !b) return null;
  const min = (b.t - a.t) / 60_000, n = b.n - a.n;
  return min >= 0.1 && n > 0 ? n / min : null;
};
export const pagesPerMinute = (id: string) => rate(seen.get(id)?.first, seen.get(id)?.last);
const left = (min: number) => (min < 60 ? `${min} min` : `${Math.floor(min / 60)} h ${min % 60} min`);

/** "about 22 min left at 27 pages a minute", or null. */
export function eta(f: Pick<FileSummary, "id" | "page_count" | "pages_done">): string | null {
  const r = pagesPerMinute(f.id);
  if (!r || !f.page_count || f.pages_done >= f.page_count) return null;
  return `about ${left(Math.ceil((f.page_count - f.pages_done) / r))} left at ${Math.round(r)} pages a minute`;
}

/**
 * Once every page is read, extraction is what takes the time (UI milestone I3): "3 of 5 documents extracted",
 * plus a time left from the documents finished while this tab watched. Null when there is nothing to measure.
 */
export function extractionProgress(f: Pick<FileSummary, "id" | "page_count" | "pages_done"> & { documents: { status: string }[] }): string | null {
  if (!f.documents.length || (f.page_count !== null && f.pages_done < f.page_count)) return null;
  const done = docsDone(f.documents), all = f.documents.length;
  if (done >= all) return null;
  const s = seen.get(f.id);
  const r = rate(s?.docFirst, s?.docLast);
  const what = `${done} of ${all} ${all === 1 ? "document" : "documents"} extracted`;
  return r ? `${what}, about ${left(Math.ceil((all - done) / r))} left` : what;
}

export function dismissFinished(id: string) { finished = finished.filter((x) => x.id !== id); emit(); }
export function dismissAllFinished() { finished = []; emit(); }
const subscribe = (l: () => void) => { listeners.add(l); return () => { listeners.delete(l); }; };
const none: Finished[] = [];
export const useFinished = () => useSyncExternalStore(subscribe, () => finished, () => none);

/** Tests only. */
export function resetProgress() { seen.clear(); finished = []; }
