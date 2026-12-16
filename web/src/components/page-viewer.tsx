"use client";
import { ChevronLeft, ChevronRight, Minus, Plus, Sheet } from "lucide-react";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { apiUrl } from "@/lib/api";
import { toRect } from "@/lib/bbox";
import { shortcutAllowed } from "@/lib/shortcuts";
import type { Evidence, InvoiceDetail } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Button } from "./ui/button";

/** Zoom steps: fit the column, then fixed multiples. Fixed classes, not inline sizes, like the rest of the app. */
const ZOOMS = ["fit", "1.5", "2", "3"] as const;
type Zoom = (typeof ZOOMS)[number];
const ZOOM_CLASS: Record<Zoom, string> = { fit: "w-full", "1.5": "w-[150%]", "2": "w-[200%]", "3": "w-[300%]" };
const ZOOM_TEXT: Record<Zoom, string> = { fit: "Fit", "1.5": "150%", "2": "200%", "3": "300%" };
const ZOOM_KEY = "docintel.zoom";
const zoomListeners = new Set<() => void>();
const readZoom = (): Zoom => { try { const z = localStorage.getItem(ZOOM_KEY) as Zoom | null; return z && ZOOMS.includes(z) ? z : "fit"; } catch { return "fit"; } };
function writeZoom(z: Zoom) { try { localStorage.setItem(ZOOM_KEY, z); } catch { /* private mode */ } zoomListeners.forEach((l) => l()); }
const subscribeZoom = (l: () => void) => { zoomListeners.add(l); return () => { zoomListeners.delete(l); }; };

/** Every field's evidence, for "Show all": drawn faintly with its name; clicking one focuses that field. */
export interface FieldBoxes { key: string; label: string; evidence: Evidence[] }

interface Props {
  fileId: string;
  pages: InvoiceDetail["pages"];
  /** File page number (as the page-image route takes it); null shows the first page. */
  pageNo: number | null;
  onPageChange: (pageNo: number) => void;
  /** Evidence of the focused field or line. */
  evidence: Evidence[];
  /** Name of the focused field or line, for the caption. */
  label?: string;
  /** Fixed width instead of measuring, for tests. */
  renderedWidth?: number;
  /** Pages shown for context that are not part of the document (the page before and after it). */
  outside?: Set<number>;
  all?: FieldBoxes[];
  onPick?: (key: string) => void;
}

/** The stored page PNG with the focused field's evidence boxes drawn over it; spreadsheet rows show their cells instead. */
export function PageViewer(props: Props) {
  if (props.pages.length === 0) return <CellSource evidence={props.label ? props.evidence : (props.all ?? []).flatMap((f) => f.evidence)} label={props.label} whole={!props.label} />;
  return <PageImage {...props} />;
}

function PageImage({ fileId, pages, pageNo, onPageChange, evidence, label, renderedWidth, outside, all, onPick }: Props) {
  // remembered across invoices; the server render draws "fit" and the client corrects after hydration
  const zoom = useSyncExternalStore(subscribeZoom, readZoom, () => "fit" as Zoom);

  const [showAll, setShowAll] = useState(false);
  const step = (d: 1 | -1) => writeZoom(ZOOMS[Math.min(ZOOMS.length - 1, Math.max(0, ZOOMS.indexOf(zoom) + d))]!);
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (!shortcutAllowed(e)) return;
      const i = ZOOMS.indexOf(zoom);
      if (e.key === "+" || e.key === "=") writeZoom(ZOOMS[Math.min(ZOOMS.length - 1, i + 1)]!);
      else if (e.key === "-") writeZoom(ZOOMS[Math.max(0, i - 1)]!);
      else if (e.key === "0") writeZoom("fit");
      else return;
      e.preventDefault();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [zoom]);
  const [box, setBox] = useState<HTMLDivElement | null>(null);
  const [measured, setMeasured] = useState(0);
  const [failed, setFailed] = useState<number | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!box || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(([e]) => e && setMeasured(e.contentRect.width));
    ro.observe(box);
    return () => ro.disconnect();
  }, [box]);

  const idx = Math.max(0, pages.findIndex((p) => p.page_no === pageNo));
  const page = pages[idx]!;
  const width = renderedWidth ?? measured;
  const boxes = evidence.filter((e) => e.page_no === page.page_no && e.bbox).map((e) => toRect(e.bbox!, page, width));
  const isOutside = !!outside?.has(page.page_no);
  const inDoc = pages.filter((p) => !outside?.has(p.page_no));
  const docIdx = inDoc.findIndex((p) => p.page_no === page.page_no);
  const faint = showAll && width > 0 ? (all ?? []).flatMap((f) => f.evidence.filter((e) => e.page_no === page.page_no && e.bbox).map((e) => ({ key: f.key, label: f.label, r: toRect(e.bbox!, page, width) }))) : [];

  // Bring the first box into view by scrolling the viewer only; the window and the form stay where they are.
  const top = boxes[0]?.y, left = boxes[0]?.x, bottom = boxes[0] && boxes[0].y + boxes[0].h;
  useEffect(() => {
    const c = scroller.current;
    if (!c || top === undefined || bottom === undefined || left === undefined) return;
    const pad = 12; // the p-3 around the page
    if (top + pad < c.scrollTop || bottom + pad > c.scrollTop + c.clientHeight) c.scrollTop = Math.max(0, top + pad - c.clientHeight / 3);
    if (left + pad < c.scrollLeft || left + pad > c.scrollLeft + c.clientWidth) c.scrollLeft = Math.max(0, left - pad);
  }, [top, bottom, left]);

  const where = new Set(evidence.map((e) => e.page_no).filter((n): n is number => n !== null));
  const unboxed = evidence.some((e) => e.page_no === page.page_no && !e.bbox);
  const caption = isOutside ? "Outside this document, shown for context"
    : !label ? "Focus a field to see where it was read"
    : evidence.length === 0 ? `${label} has no evidence on the page`
    : boxes.length ? `${label}, highlighted below`
    : unboxed ? `${label} is on this page, but no box was recorded`
    : where.size === 0 ? `${label} comes from ${evidence.map((e) => e.cell).filter(Boolean).join(", ") || "no page"}`
    : `${label} is on page ${[...where].map((n) => n - inDoc[0]!.page_no + 1).join(", ")}`;
  const pageText = isOutside ? `File page ${page.page_no}, outside this document` : `Page ${docIdx + 1} of ${inDoc.length}`;

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex min-h-11 shrink-0 flex-wrap items-center gap-x-2 border-b border-rule px-3 py-1.5 xl:py-0">
        <Button size="sm" variant="ghost" aria-label="Previous page" disabled={idx === 0} onClick={() => onPageChange(pages[idx - 1]!.page_no)} className="w-7 px-0">
          <ChevronLeft aria-hidden strokeWidth={1.5} />
        </Button>
        <span className={cn("min-w-24 text-center text-meta", isOutside ? "text-caution" : "text-ink")} aria-live="polite">{pageText}</span>
        <Button size="sm" variant="ghost" aria-label="Next page" disabled={idx === pages.length - 1} onClick={() => onPageChange(pages[idx + 1]!.page_no)} className="w-7 px-0">
          <ChevronRight aria-hidden strokeWidth={1.5} />
        </Button>
        <span className="ml-1 hidden h-5 w-px bg-rule sm:block" />
        <Button size="sm" variant="ghost" aria-label="Zoom out" aria-keyshortcuts="-" disabled={zoom === "fit"} onClick={() => step(-1)} className="w-7 px-0"><Minus aria-hidden strokeWidth={1.5} /></Button>
        <button type="button" onClick={() => writeZoom("fit")} aria-label={`Zoom ${ZOOM_TEXT[zoom]}, fit to width`} aria-keyshortcuts="0"
          className="h-7 min-w-11 rounded-md px-1 text-meta text-ink-2 hover:bg-shade hover:text-ink focus-visible:outline-2 focus-visible:outline-ledger">{ZOOM_TEXT[zoom]}</button>
        <Button size="sm" variant="ghost" aria-label="Zoom in" aria-keyshortcuts="+" disabled={zoom === "3"} onClick={() => step(1)} className="w-7 px-0"><Plus aria-hidden strokeWidth={1.5} /></Button>
        {all && all.length > 0 && (
          <button type="button" aria-pressed={showAll} onClick={() => setShowAll(!showAll)}
            className={cn("ml-1 hidden h-7 whitespace-nowrap sm:inline-block rounded-md px-2 text-meta focus-visible:outline-2 focus-visible:outline-ledger", showAll ? "bg-shade font-medium text-ink" : "text-ink-2 hover:bg-shade hover:text-ink")}>
            Show all fields
          </button>
        )}
        <span className="order-last w-full min-w-0 truncate pb-0.5 text-meta text-ink-2 xl:order-none xl:ml-auto xl:w-auto xl:pb-0" title={caption}>{caption}</span>
      </div>
      <div ref={scroller} className="min-h-0 flex-1 overflow-auto bg-shade p-3">
        <div ref={setBox} className={cn("relative bg-sheet shadow-[0_0_0_1px_var(--color-rule),0_1px_2px_rgb(28_27_25/0.08)]", ZOOM_CLASS[zoom], isOutside && "opacity-60")}>
          {failed === page.page_no ? (
            <p role="alert" className="flex aspect-[1/1.414] items-center justify-center p-6 text-center text-meta text-alert">Page image could not be loaded. Reload to try again.</p>
          ) : (
            // A plain <img>: page images are private, no-store and already sized, so next/image adds nothing.
            // eslint-disable-next-line @next/next/no-img-element
            <img
              key={page.page_no}
              src={apiUrl(`/files/${encodeURIComponent(fileId)}/pages/${page.page_no}/image`)}
              alt={isOutside ? `File page ${page.page_no}, outside this document` : `Page ${docIdx + 1} of ${inDoc.length} of the document`}
              width={page.width}
              height={page.height}
              onError={() => setFailed(page.page_no)}
              className="block h-auto w-full select-none"
              draggable={false}
            />
          )}
          {width > 0 && (boxes.length > 0 || faint.length > 0) && (
            <svg aria-hidden className="pointer-events-none absolute left-0 top-0" width={width} height={(width * page.height) / page.width}>
              {faint.map(({ key, label: l, r }, i) => (
                // a mouse shortcut to the field; keyboard users reach the same field with Tab
                <g key={`f${i}`} data-field-box={key} className="pointer-events-auto cursor-pointer" onClick={() => onPick?.(key)}>
                  <rect x={r.x} y={r.y} width={r.w} height={r.h} rx={2} className="fill-ink/5 stroke-ink-3" strokeWidth={1} strokeDasharray="3 2" />
                  <text x={r.x} y={Math.max(10, r.y - 3)} className="pointer-events-none fill-ink-2 text-key">{l}</text>
                </g>
              ))}
              {boxes.map((r, i) => (
                <rect key={i} data-evidence x={r.x} y={r.y} width={r.w} height={r.h} rx={2}
                  className="fill-ledger/15 stroke-ledger" strokeWidth={1.5} />
              ))}
            </svg>
          )}
        </div>
      </div>
    </div>
  );
}

const colNum = (c: string) => [...c].reduce((n, ch) => n * 26 + ch.charCodeAt(0) - 64, 0);
const colName = (n: number): string => (n <= 0 ? "" : colName(Math.floor((n - 1) / 26)) + String.fromCharCode(65 + ((n - 1) % 26)));

/** Spreadsheet evidence: the sheet and cells the value came from, drawn as a small grid around them. */
function CellSource({ evidence, label, whole }: { evidence: Evidence[]; label?: string; whole?: boolean }) {
  const refs = evidence.map((e) => e.cell).filter((c): c is string => !!c);
  const parsed = refs.map((r) => /^(?:'?(.+?)'?!)?\$?([A-Z]{1,3})\$?(\d+)$/.exec(r)).filter((m): m is RegExpExecArray => !!m);
  const sheet = parsed[0]?.[1];
  const cells = parsed.filter((m) => m[1] === sheet).map((m) => ({ c: colNum(m[2]!), r: Number(m[3]) }));
  const hit = new Set(cells.map((x) => `${x.c}:${x.r}`));
  const cols = cells.length ? range(Math.max(1, Math.min(...cells.map((x) => x.c)) - 1), Math.max(...cells.map((x) => x.c)) + 1) : [];
  const rows = cells.length ? range(Math.max(1, Math.min(...cells.map((x) => x.r)) - 2), Math.max(...cells.map((x) => x.r)) + 2) : [];

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-11 shrink-0 items-center gap-2 border-b border-rule px-3 text-meta">
        <Sheet aria-hidden size={16} strokeWidth={1.5} className="text-ink-3" />
        <span className="text-ink">Spreadsheet row</span>
        <span className="ml-auto text-ink-2">No page image: values were read from cells</span>
      </div>
      <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-auto bg-shade p-6">
        {!label && refs.length === 0 ? (
          <p className="text-meta text-ink-2">Focus a field to see the cell it came from.</p>
        ) : refs.length === 0 ? (
          <p className="text-meta text-ink-2">{label} has no cell reference.</p>
        ) : (
          <>
            <p className="text-meta text-ink-2">
              {whole ? "This row's values come from " : `${label} comes from `}{refs.map((r, i) => <span key={r}>{i > 0 && ", "}<span className="font-medium text-ink">{r}</span></span>)}
            </p>
            {cols.length > 0 && cols.length <= 12 && (
              <table aria-hidden className="w-fit border-collapse bg-sheet text-xs text-ink-3 shadow-[0_0_0_1px_var(--color-rule-strong)]">
                <thead>
                  <tr>
                    <th className="h-6 w-10 border border-rule bg-shade font-normal" />
                    {cols.map((c) => <th key={c} className="h-6 w-20 border border-rule bg-shade font-normal">{colName(c)}</th>)}
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r}>
                      <th className="h-7 border border-rule bg-shade px-2 text-right font-normal">{r}</th>
                      {cols.map((c) => <td key={c} className={hit.has(`${c}:${r}`) ? "border-2 border-ledger bg-ledger-soft" : "border border-rule"} />)}
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {sheet && <p className="text-xs text-ink-3">Sheet “{sheet}”</p>}
          </>
        )}
      </div>
    </div>
  );
}

const range = (a: number, b: number) => Array.from({ length: b - a + 1 }, (_, i) => a + i);
