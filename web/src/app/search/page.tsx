"use client";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Download, X } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { Kbd } from "@/components/kbd";
import { Notice, SkeletonRows, ToggleGroup } from "@/components/ui/kit";
import { downloadCsv, toCsv } from "@/lib/csv";
import { issueCounts } from "@/lib/issues";
import { useShortcutsOn } from "@/lib/shortcuts";
import { ReviewStatusStamp } from "@/components/stamp";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, ApiError } from "@/lib/api";
import { errorMessage } from "@/lib/errors";
import { REVIEW_STATUS_LABELS } from "@/lib/labels";
import { fmtMoney, isDecimal } from "@/lib/money";
import { invoicePath, useSearch } from "@/lib/queries";
import type { ParsedQuery, ReviewStatus, SearchHit, SearchResponse } from "@/lib/types";
import { cn, fmtDate, fmtInt } from "@/lib/utils";

type Mode = "hybrid" | "keyword" | "semantic" | "smart";
type FilterKey = "supplier" | "date_from" | "date_to" | "min_total" | "max_total" | "currency" | "status";
type Filters = Partial<Record<FilterKey, string>>;
/** One search as sent. Never smart: a smart sentence is turned into this form once it is read. */
interface Applied { q: string; mode: Exclude<Mode, "smart">; filters: Filters; offset: number }
type Note = { kind: "understood"; sentence: string; query: string | null } | { kind: "limited" } | { kind: "unparsed" } | null;

const LIMIT = 20;
const MODES: { mode: Mode; label: string; hint: string }[] = [
  { mode: "hybrid", label: "Hybrid", hint: "Your words and their meaning together" },
  { mode: "keyword", label: "Keyword", hint: "Exact words, invoice numbers and supplier names" },
  { mode: "semantic", label: "Meaning", hint: "Invoices about the same thing, even in other words" },
  { mode: "smart", label: "Smart", hint: "Write a sentence, like “catering over 500 last quarter”. It becomes filters you can change" },
];
const FILTERS: { key: FilterKey; label: string }[] = [
  { key: "supplier", label: "Supplier" },
  { key: "date_from", label: "Date from" },
  { key: "date_to", label: "Date to" },
  { key: "min_total", label: "Minimum total" },
  { key: "max_total", label: "Maximum total" },
  { key: "currency", label: "Currency" },
  { key: "status", label: "Status" },
];
const PARSED_KEYS = ["supplier", "date_from", "date_to", "min_total", "max_total", "currency"] as const satisfies readonly (keyof ParsedQuery & FilterKey)[];

const MATCHED: Record<NonNullable<SearchHit["matched"]> | "none", string> = {
  exact_id: "Exact invoice number",
  keyword: "Has your words",
  semantic: "Close in meaning",
  both: "Your words and close in meaning",
  trigram: "Similar spelling of number or supplier",
  none: "Fits the filters",
};

function toQs(a: Applied | (Omit<Applied, "mode"> & { mode: Mode })): string {
  const qs = new URLSearchParams();
  if (a.q) qs.set("q", a.q);
  qs.set("mode", a.mode);
  for (const { key } of FILTERS) if (a.filters[key]) qs.set(key, a.filters[key]);
  qs.set("limit", String(LIMIT));
  if (a.offset) qs.set("offset", String(a.offset));
  return qs.toString();
}

function fromUrl(sp: URLSearchParams | null): Applied | null {
  if (!sp) return null;
  const filters: Filters = {};
  for (const { key } of FILTERS) { const v = sp.get(key); if (v) filters[key] = v; }
  const q = sp.get("q") ?? "";
  if (!q && !Object.keys(filters).length) return null;
  const m = sp.get("mode");
  const mode = m === "keyword" || m === "semantic" ? m : "hybrid"; // a pasted smart link runs as hybrid, not as a parse
  return { q, mode, filters, offset: Math.max(0, Number(sp.get("offset")) || 0) };
}

/** Smart's reading of a sentence becomes a plain hybrid search with explicit filters, so editing a chip
 *  never asks for a new parse (which would bring a removed filter back). Explicit filters win, as on the server. */
function lift(sent: Omit<Applied, "mode">, parsed: ParsedQuery): Applied {
  const filters: Filters = {};
  for (const k of PARSED_KEYS) { const v = parsed[k]; if (v !== null && v !== undefined && v !== "") filters[k] = String(v); }
  return { q: parsed.semantic_query ?? "", mode: "hybrid", filters: { ...filters, ...sent.filters }, offset: 0 };
}

function shown(key: FilterKey, v: string): string {
  if (key === "date_from" || key === "date_to") return fmtDate(v);
  if (key === "min_total" || key === "max_total") return fmtMoney(v);
  if (key === "status") return REVIEW_STATUS_LABELS[v as ReviewStatus] ?? v;
  return v;
}

function problem(e: unknown): string {
  if (!(e instanceof ApiError)) return errorMessage("network");
  if (e.status === 503) return "Meaning search is unavailable right now. Use keyword search, or try again in a few minutes.";
  if (e.status === 422) return `A search value is not valid${e.detail ? ` (${e.detail})` : ""}. Change it and search again.`;
  return errorMessage(e.code);
}

export default function SearchPage() {
  const qc = useQueryClient();
  const sp = useSearchParams();
  const [initial] = useState(() => fromUrl(sp));
  const [draft, setDraft] = useState(initial?.q ?? "");
  const [mode, setMode] = useState<Mode>(initial?.mode ?? "hybrid");
  const [applied, setApplied] = useState<Applied | null>(initial);
  const [note, setNote] = useState<Note>(null);
  const [editing, setEditing] = useState<FilterKey | null>(null);
  const box = useRef<HTMLInputElement>(null);
  // Bumped by every change to the search. A typed search that answers after a later change (a chip
  // edit, a page, a mode) is out of date and must not overwrite it.
  const latest = useRef(0);
  const qs = applied && toQs(applied);
  const results = useSearch(qs);

  // The search lives in the URL, so Back from an invoice returns to the same results.
  useEffect(() => {
    window.history.replaceState(window.history.state, "", qs ? `?${qs}` : window.location.pathname);
  }, [qs]);

  // "/" is owned by the app shell, which focuses the box marked data-search-box on this page.
  const keysOn = useShortcutsOn();

  // A typed search is sent once; whatever comes back is put in the cache under the search it stands for.
  const submit = useMutation({
    mutationFn: (s: Omit<Applied, "mode"> & { mode: Mode; n: number }) => api.get<SearchResponse>(`/search?${toQs(s)}`),
    onSuccess: (d, s) => {
      if (s.n !== latest.current) return;
      const next: Applied = d.parsed ? lift(s, d.parsed) : { ...s, mode: s.mode === "smart" ? "hybrid" : s.mode };
      qc.setQueryData(["search", toQs(next)], d);
      setNote(d.parsed ? { kind: "understood", sentence: s.q, query: d.parsed.semantic_query ?? null } : d.smart_limited ? { kind: "limited" } : s.mode === "smart" ? { kind: "unparsed" } : null);
      setEditing(null);
      setApplied(next);
    },
  });

  const filters = applied?.filters ?? {};
  function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    const q = draft.trim();
    if (!q && !Object.keys(filters).length) return;
    // A new sentence sets its own filters; only the status (which smart never reads) carries over.
    const keep = mode === "smart" ? (filters.status ? { status: filters.status } : {}) : filters;
    submit.mutate({ q, mode, filters: keep, offset: 0, n: ++latest.current });
  }
  /** Any change after a typed search: the typed one, if still running, no longer counts. */
  function apply(next: Applied | null) {
    latest.current++;
    submit.reset();
    setApplied(next);
  }
  function setFilters(next: Filters) {
    const q = applied?.q ?? draft.trim();
    // Like the search box, an empty search (no words, no filters) is not sent: the list is cleared.
    if (!q && !Object.keys(next).length) { setNote(null); apply(null); return; }
    apply({ q, mode: applied?.mode ?? (mode === "smart" ? "hybrid" : mode), filters: next, offset: 0 });
  }
  function pickMode(m: Mode) {
    setMode(m);
    if (m !== "smart" && applied) {
      setNote((n) => (n?.kind === "understood" ? n : null));
      apply({ ...applied, mode: m, offset: 0 });
    }
  }

  const data = submit.isPending ? undefined : results.data;
  const error = submit.error ?? results.error;
  const hint = MODES.find((m) => m.mode === mode)!.hint;
  const unused = FILTERS.filter((f) => !(f.key in filters) && f.key !== editing);

  return (
    <div className="flex flex-col gap-5">
      <title>Search – Docintel</title>
      <h1 className="text-xl font-medium">Search</h1>

      <form role="search" onSubmit={onSubmit} className="flex max-w-3xl flex-col gap-2">
        <div className="flex gap-2">
          <div className="relative flex-1">
            <Input ref={box} data-search-box type="search" aria-label="Search invoices" value={draft} onChange={(e) => setDraft(e.target.value)}
              placeholder={mode === "smart" ? "catering over 500 last quarter" : "Invoice number, supplier or what it was for"} className="pr-8 [&::-webkit-search-cancel-button]:appearance-none" maxLength={500} />
            {!draft && keysOn && <Kbd aria-hidden className="pointer-events-none absolute top-1/2 right-2.5 -translate-y-1/2">/</Kbd>}
          </div>
          <Button type="submit" variant="primary" size="lg" disabled={submit.isPending}>{submit.isPending ? (submit.variables?.mode === "smart" ? "Reading" : "Searching") : "Search"}</Button>
        </div>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <ToggleGroup label="Search mode" value={mode} onChange={pickMode} options={MODES.map((m) => ({ value: m.mode, label: m.label }))} />
          <span className="text-meta text-ink-3">{hint}</span>
        </div>
      </form>

      <div role="group" aria-label="Filters" className="flex flex-wrap items-center gap-2">
        {FILTERS.filter((f) => f.key in filters || f.key === editing).map(({ key, label }) =>
          editing === key ? (
            <ChipEditor key={key} k={key} label={label} value={filters[key] ?? ""}
              onApply={(v) => { setEditing(null); setFilters({ ...filters, [key]: v }); }} onCancel={() => setEditing(null)} />
          ) : (
            <span key={key} className="inline-flex h-7 items-stretch overflow-hidden rounded-md border border-rule-strong bg-sheet text-meta">
              <button type="button" onClick={() => setEditing(key)} title="Change"
                className="px-2 hover:bg-shade focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ledger">
                <span className="text-ink-3">{label}:</span> {shown(key, filters[key]!)}
              </button>
              <button type="button" aria-label={`Remove ${label.toLowerCase()}`}
                onClick={() => { const { [key]: _gone, ...rest } = filters; setFilters(rest); }}
                className="border-l border-rule px-1.5 text-ink-3 hover:bg-shade hover:text-ink focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ledger">
                <X aria-hidden size={14} strokeWidth={1.5} />
              </button>
            </span>
          ),
        )}
        {unused.length > 0 && <AddFilter options={unused} onAdd={setEditing} />}
      </div>

      {note && (note.kind === "understood"
        ? <p className="max-w-3xl text-meta text-ink-2">{noteText(note, Object.keys(filters).length > 0)}</p>
        : <Notice tone="caution" className="max-w-3xl">{noteText(note, Object.keys(filters).length > 0)}</Notice>)}
      {error && <Notice tone="alert" className="max-w-3xl">{problem(error)}</Notice>}

      {applied && !error && (
        <Results data={data} loading={submit.isPending || results.isPending} applied={applied} onPage={(offset) => apply({ ...applied, offset })} />
      )}
      {!applied && !submit.isPending && (
        // audit S16: something useful before the first search
        <div className="flex max-w-3xl flex-col items-start gap-3 rounded-lg border border-rule bg-sheet px-4 py-4">
          <Button onClick={() => { setNote(null); apply({ q: "", mode: "hybrid", filters: { status: "needs_review" }, offset: 0 }); }}>Show invoices that need review</Button>
          <p className="text-meta text-ink-2">
            Or type an invoice number, a supplier or what the invoice was for. Smart mode reads a sentence such as
            “cleaning over 500 last quarter” into filters you can change.
          </p>
        </div>
      )}
    </div>
  );
}

function noteText(n: NonNullable<Note>, hasFilters: boolean): string {
  if (n.kind === "limited") return "Smart search is rate-limited right now, so these are normal search results for your words. Try smart search again in a minute.";
  if (n.kind === "unparsed") return "Smart search could not read any filters from this sentence, so these are normal search results for your words.";
  if (!n.query) return `Smart search read “${n.sentence}” as ${hasFilters ? "the filters above. Change or remove any of them." : "nothing it could search for."}`;
  return `Smart search read “${n.sentence}” as a search for “${n.query}”${hasFilters ? " with the filters above. Change or remove any of them." : ", with no filters."}`;
}

/** Choosing in the list only selects; the button adds. Arrow keys on a select must not act on their own. */
function AddFilter({ options, onAdd }: { options: { key: FilterKey; label: string }[]; onAdd: (k: FilterKey) => void }) {
  const [pick, setPick] = useState<FilterKey | "">("");
  const chosen = options.some((o) => o.key === pick) ? (pick as FilterKey) : options[0]!.key;
  return (
    <span className="inline-flex h-7 items-stretch overflow-hidden rounded-md border border-dashed border-rule-strong bg-sheet text-meta">
      <select aria-label="Filter to add" value={chosen} onChange={(e) => setPick(e.target.value as FilterKey)}
        className="bg-transparent pr-1 pl-2 text-ink-2 hover:text-ink focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ledger">
        {options.map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}
      </select>
      <button type="button" onClick={() => onAdd(chosen)}
        className="border-l border-dashed border-rule-strong px-2 text-ink-2 hover:bg-shade hover:text-ink focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ledger">
        Add filter
      </button>
    </span>
  );
}

function ChipEditor({ k, label, value, onApply, onCancel }: { k: FilterKey; label: string; value: string; onApply: (v: string) => void; onCancel: () => void }) {
  const [v, setV] = useState(value || (k === "status" ? "needs_review" : ""));
  const bad = !v.trim() ? "Enter a value"
    : (k === "min_total" || k === "max_total") && !isDecimal(v.trim()) ? "Use a number like 500 or 1250.00"
    : k === "currency" && !/^[A-Za-z]{3}$/.test(v.trim()) ? "Use a three-letter code like GBP" : null;
  const field = "h-7 rounded-[4px] border-0 bg-transparent px-1.5 text-meta text-ink outline-none";
  const showBad = bad !== null && v !== ""; // an empty field just keeps Apply off; a wrong value says why
  const msgId = `chip-${k}-problem`;
  const common = { "aria-label": label, autoFocus: true, onKeyDown: (e: React.KeyboardEvent) => { if (e.key === "Escape") { e.preventDefault(); onCancel(); } } };
  return (
    <span className="inline-flex items-center gap-2">
    <form onSubmit={(e) => { e.preventDefault(); if (!bad) onApply(k === "currency" ? v.trim().toUpperCase() : v.trim()); }}
      className={cn("inline-flex h-7 items-center gap-1 rounded-md border bg-sheet pl-2 text-meta outline-2", showBad ? "border-alert outline-alert/15" : "border-ledger outline-ledger/20")}>
      <span className="text-ink-3">{label}:</span>
      {k === "status" ? (
        <select {...common} value={v} onChange={(e) => setV(e.target.value)} className={field}>
          {(Object.keys(REVIEW_STATUS_LABELS) as ReviewStatus[]).map((s) => <option key={s} value={s}>{REVIEW_STATUS_LABELS[s]}</option>)}
        </select>
      ) : (
        <input {...common} value={v} onChange={(e) => setV(e.target.value)} aria-invalid={showBad} aria-describedby={showBad ? msgId : undefined}
          type={k === "date_from" || k === "date_to" ? "date" : "text"} inputMode={k === "min_total" || k === "max_total" ? "decimal" : undefined}
          className={cn(field, k === "currency" ? "w-14" : k.endsWith("total") ? "w-24" : k === "supplier" ? "w-48" : "")} />
      )}
      <button type="submit" disabled={!!bad} className="h-full border-l border-rule px-2 text-ledger hover:bg-ledger-soft disabled:text-ink-3 disabled:hover:bg-transparent">Apply</button>
    </form>
    {showBad && <span id={msgId} className="text-meta text-alert">{bad}</span>}
    </span>
  );
}

function Results({ data, loading, applied, onPage }: { data: SearchResponse | undefined; loading: boolean; applied: Applied; onPage: (offset: number) => void }) {
  if (!data) return loading ? <SkeletonRows label="Searching" cols={7} /> : null;
  const { items, total } = data;
  if (!items.length && applied.offset === 0) return <p className="text-ink-2">Nothing found. Try fewer words, another mode, or remove a filter.</p>;
  const from = applied.offset + 1;
  const to = applied.offset + items.length;
  const order = applied.q ? "best first" : "newest first";
  function csv() {
    downloadCsv("search-results.csv", toCsv(["Invoice number", "Supplier", "Invoice date", "Currency", "Total", "Review", "Errors", "Warnings", "Match"],
      items.map((h) => [h.invoice_number, h.supplier_name, h.invoice_date, h.currency, h.total, REVIEW_STATUS_LABELS[h.review_status], h.issue_counts?.error, h.issue_counts?.warning, MATCHED[h.matched ?? "none"]])));
  }
  const count = total > items.length ? `${fmtInt(from)}–${fmtInt(to)} of ${fmtInt(total)} candidates, ${order}` : `${fmtInt(total)} ${total === 1 ? "candidate" : "candidates"}, ${order}`;
  return (
    <section aria-label="Results" className="flex flex-col gap-2">
      <div className="flex items-center gap-3">
        <p className="text-meta text-ink-3" aria-live="polite">{count}</p>
        <Button size="sm" variant="ghost" className="ml-auto" onClick={csv}><Download aria-hidden strokeWidth={1.5} />Download CSV</Button>
      </div>
      <div className="overflow-x-auto rounded-lg border border-rule bg-sheet">
        <table className="ledger w-full border-collapse text-left">
          <thead className="text-meta text-ink-3">
            <tr>
              <th scope="col" className="h-9 px-3 font-medium">Invoice</th>
              <th scope="col" className="px-3 font-medium">Supplier</th>
              <th scope="col" className="px-3 font-medium">Date</th>
              <th scope="col" className="px-3 text-right font-medium">Total</th>
              <th scope="col" className="px-3 font-medium">Review</th>
              <th scope="col" className="px-3 font-medium">Issues</th>
              <th scope="col" className="px-3 font-medium">Match</th>
            </tr>
          </thead>
          <tbody>
            {items.map((h) => (
              <tr key={h.id}>
                <td className="max-w-[14rem] truncate whitespace-nowrap px-3 py-2.5" title={h.invoice_number ?? undefined}>
                  <Link href={invoicePath(h.id)} className={cn("font-medium underline-offset-2 hover:underline focus-visible:underline", h.invoice_number ? "text-ink" : "text-ink-2")}>
                    {h.invoice_number ?? "No invoice number"}
                  </Link>
                </td>
                <td className="max-w-[16rem] truncate px-3 py-2.5 text-ink-2" title={h.supplier_name ?? undefined}>{h.supplier_name ?? <span className="text-ink-3">Unknown</span>}</td>
                <td className="whitespace-nowrap px-3 py-2.5 text-ink-2">{h.invoice_date && fmtDate(h.invoice_date)}</td>
                <td className="whitespace-nowrap px-3 py-2.5 text-right">{h.total !== null && <><span className="text-ink-3">{h.currency}</span> {fmtMoney(h.total)}</>}</td>
                <td className="px-3 py-2.5"><ReviewStatusStamp status={h.review_status} /></td>
                <td className={cn("whitespace-nowrap px-3 py-2.5 text-meta", h.issue_counts?.error ? "text-alert" : h.issue_counts?.warning ? "text-caution" : "text-ink-3")}>
                  {/* an older server sends no counts: say nothing rather than guess */}
                  {!h.issue_counts ? <span aria-label="Not known">–</span> : h.issue_counts.error || h.issue_counts.warning ? issueCounts(h.issue_counts) : "None"}
                </td>
                <td className="px-3 py-2.5 text-meta text-ink-2">{MATCHED[h.matched ?? "none"]}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {total > LIMIT && (
        <nav aria-label="Pages" className="flex items-center justify-end gap-3 text-meta text-ink-2">
          <Button size="sm" disabled={applied.offset === 0} onClick={() => onPage(Math.max(0, applied.offset - LIMIT))}>Previous</Button>
          <Button size="sm" disabled={to >= total} onClick={() => onPage(applied.offset + LIMIT)}>Next</Button>
        </nav>
      )}
    </section>
  );
}
