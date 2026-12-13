"use client";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Check, CircleSlash, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useId, useState } from "react";
import { Stamp } from "@/components/stamp";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { EmptyState, LoadFailed, Notice, SkeletonRows, ToggleGroup } from "@/components/ui/kit";
import { Label } from "@/components/ui/label";
import { api, ApiError } from "@/lib/api";
import { errorMessage } from "@/lib/errors";
import { diffAmounts, fmtMoney } from "@/lib/money";
import { fetchAll, invoicePath, roleAllows, useAllFileInvoices, useMe, useReconciliation } from "@/lib/queries";
import type { FileSummary, InvoiceSummary, ReconciliationItem } from "@/lib/types";
import { cn, fmtDate, fmtDateTime, fmtInt } from "@/lib/utils";

type Outcome = ReconciliationItem["outcome"];
const DIFF_LABELS: Record<string, string> = {
  total: "Total", subtotal: "Subtotal", tax: "Tax", invoice_date: "Invoice date", currency: "Currency", line_count: "Number of lines", line_sum: "Lines add up to",
};
const MONEY = new Set(["total", "subtotal", "tax", "line_sum"]);
const PAGE = 50;

function value(field: string, v: string | null) {
  if (v === null) return <span className="text-ink-3">No value</span>;
  return MONEY.has(field) ? fmtMoney(v) : field === "invoice_date" ? fmtDate(v) : v;
}

export default function ReconcilePage() {
  const sp = useSearchParams();
  const [id, setId] = useState<string | null>(() => sp?.get("id") ?? null);
  const [left, setLeft] = useState("");
  const [right, setRight] = useState("");
  const [show, setShow] = useState<Outcome | "all">("all");
  const me = useMe();
  const canCompare = roleAllows(me.data?.role, "reviewer");
  // every finished file, page by page, so an older file can still be picked (Fable S7)
  const finished = useQuery({
    queryKey: ["files", "all", "finished"],
    queryFn: async ({ signal }) => [...await fetchAll<FileSummary>("/files?status=completed", signal), ...await fetchAll<FileSummary>("/files?status=completed_with_errors", signal)]
      .sort((a, b) => b.created_at.localeCompare(a.created_at)),
    staleTime: 30_000,
  });
  const files = finished.data ?? [];
  const rec = useReconciliation(id);

  // The comparison lives in the URL, so Back from an invoice returns to it.
  useEffect(() => {
    window.history.replaceState(window.history.state, "", id ? `?id=${encodeURIComponent(id)}` : window.location.pathname);
  }, [id]);

  const compare = useMutation({
    mutationFn: () => api.post<{ id: string }>("/reconciliations", { left_file_id: left, right_file_id: right }),
    onSuccess: (d) => { setShow("all"); setId(d.id); },
  });
  const same = left !== "" && left === right;

  return (
    <div className="flex flex-col gap-5">
      <title>Reconcile – Docintel</title>
      <header>
        <h1 className="text-xl font-medium">Reconcile</h1>
        <p className="mt-1 max-w-2xl text-ink-2">Pair the invoices in two files, such as a batch of PDFs and a supplier register, and see where they disagree.</p>
      </header>

      {canCompare ? (
        <form onSubmit={(e) => { e.preventDefault(); compare.mutate(); }} className="flex flex-wrap items-end gap-3">
          <FilePicker label="Left file" value={left} onChange={setLeft} files={files} />
          <FilePicker label="Right file" value={right} onChange={setRight} files={files} />
          <Button type="submit" variant="primary" size="lg" disabled={!left || !right || same || compare.isPending}>{compare.isPending ? "Comparing" : "Compare"}</Button>
          {same && <p className="w-full text-meta text-caution">Choose two different files.</p>}
          {finished.isSuccess && !files.length && <p className="w-full text-meta text-ink-2">No finished files yet. Files appear here once processing completes.</p>}
          {compare.error && <Notice tone="alert" className="w-full">{errorMessage(compare.error instanceof ApiError ? compare.error.code : "network")}</Notice>}
        </form>
      ) : me.data && (
        <p className="text-ink-2">Starting a comparison needs reviewer access. You can open a comparison someone sends you a link to.</p>
      )}

      {id && (rec.isPending ? <SkeletonRows label="Loading comparison" cols={3} />
        : !rec.data ? (rec.error instanceof ApiError && rec.error.status === 404
          ? <EmptyState title="Comparison not found" href="/reconcile" action="Start a new comparison">It may have been deleted, or the link is wrong.</EmptyState>
          : <LoadFailed message={errorMessage(rec.error instanceof ApiError ? rec.error.code : "network")} onRetry={() => void rec.refetch()} retrying={rec.isFetching} />)
        : <Result key={rec.data.id} rec={rec.data} names={Object.fromEntries(files.map((f) => [f.id, f.original_name]))} show={show} onShow={setShow} />)}
    </div>
  );
}

/** Type to filter: a text field with the finished files as suggestions; the name chosen picks the file. */
/** The name a file is picked by: its own name, or with when it arrived when another file has the same name. */
export function pickerLabels(files: FileSummary[]): Map<string, string> {
  const count = new Map<string, number>();
  for (const f of files) count.set(f.original_name, (count.get(f.original_name) ?? 0) + 1);
  return new Map(files.map((f) => [f.id, count.get(f.original_name)! > 1 ? `${f.original_name} (received ${fmtDateTime(f.created_at)})` : f.original_name]));
}

function FilePicker({ label, value, onChange, files }: { label: string; value: string; onChange: (id: string) => void; files: FileSummary[] }) {
  const id = useId();
  const labels = pickerLabels(files);
  const byLabel = new Map([...labels].map(([fid, l]) => [l, fid]));
  const [text, setText] = useState(() => labels.get(value) ?? "");
  const pick = (t: string) => { setText(t); onChange(byLabel.get(t) ?? ""); };
  // Text typed before the file list loaded: resolve it once the list arrives, so the selection is never
  // silently empty while the box shows a valid name.
  const resolved = byLabel.get(text) ?? "";
  useEffect(() => { if (text !== "" && resolved !== value) onChange(resolved); }, [text, resolved, value, onChange]);
  const unknown = text !== "" && !byLabel.has(text);
  return (
    <div className="flex w-80 max-w-full flex-col gap-1">
      <Label htmlFor={`${id}-f`}>{label}</Label>
      <Input id={`${id}-f`} list={`${id}-l`} value={text} onChange={(e) => pick(e.target.value)} placeholder="Type to find a file" autoComplete="off"
        aria-invalid={unknown || undefined} aria-describedby={unknown ? `${id}-e` : undefined} />
      <datalist id={`${id}-l`}>{[...labels].map(([fid, l]) => <option key={fid} value={l} />)}</datalist>
      {unknown && <p id={`${id}-e`} className="text-xs text-ink-3">Pick a finished file from the list.</p>}
    </div>
  );
}

function Result({ rec, names, show, onShow }: {
  rec: NonNullable<ReturnType<typeof useReconciliation>["data"]>; names: Record<string, string>; show: Outcome | "all"; onShow: (o: Outcome | "all") => void;
}) {
  const [offset, setOffset] = useState(0);
  const leftName = names[rec.left_file_id] ?? "the left file";
  const rightName = names[rec.right_file_id] ?? "the right file";
  // number, supplier and total for every row: every page of each file's invoices, not just the first 100 (Fable S7)
  const leftInv = useAllFileInvoices(rec.left_file_id);
  const rightInv = useAllFileInvoices(rec.right_file_id);
  const byId = new Map([...(leftInv.data ?? []), ...(rightInv.data ?? [])].map((i) => [i.id, i]));
  const s = rec.summary;
  const all = s.match + s.mismatch + s.missing_left + s.missing_right;
  const counts: { key: Outcome | "all"; n: number; label: string }[] = [
    { key: "all", n: all, label: "in all" },
    { key: "mismatch", n: s.mismatch, label: s.mismatch === 1 ? "differs" : "differ" },
    { key: "missing_right", n: s.missing_right, label: `only in ${leftName}` },
    { key: "missing_left", n: s.missing_left, label: `only in ${rightName}` },
    { key: "match", n: s.match, label: "match" },
  ];
  const items = rec.items.filter((i) => show === "all" || i.outcome === show);
  const page = items.slice(offset, offset + PAGE);

  return (
    <section aria-labelledby="result-h" className="flex flex-col gap-3">
      <h2 id="result-h" className="text-section font-medium">
        {leftName} <span className="font-normal text-ink-3">against</span> {rightName}
        <span className="ml-2 text-meta font-normal text-ink-3">compared {fmtDateTime(rec.created_at)}</span>
      </h2>
      <ToggleGroup label="Summary, choose one to show only those" value={show} onChange={(k) => { setOffset(0); onShow(k); }}
        options={counts.map((c) => ({ value: c.key, label: <><span className="font-medium">{fmtInt(c.n)}</span> {c.label}</> }))} />

      <div className="overflow-x-auto rounded-lg border border-rule bg-sheet">
        <table className="ledger w-full min-w-[44rem] table-fixed border-collapse text-left">
          <colgroup><col className="w-36" /><col /><col /></colgroup>
          <thead className="text-meta text-ink-3">
            <tr>
              <th scope="col" className="h-9 px-3 font-medium">Outcome</th>
              <th scope="col" className="truncate px-3 font-medium" title={leftName}>{leftName}</th>
              <th scope="col" className="truncate px-3 font-medium" title={rightName}>{rightName}</th>
            </tr>
          </thead>
          {page.map((it, n) => <Pair key={`${it.left_id}-${it.right_id}-${offset + n}`} it={it} byId={byId} leftName={leftName} rightName={rightName} />)}
        </table>
        {!items.length && <p className="px-3 py-6 text-ink-2">{all ? "None of this kind." : "Neither file has any invoices to compare."}</p>}
      </div>
      {items.length > PAGE && (
        <nav aria-label="Pages" className="flex items-center justify-end gap-3 text-meta text-ink-2">
          <span>{fmtInt(offset + 1)}–{fmtInt(Math.min(offset + PAGE, items.length))} of {fmtInt(items.length)}</span>
          <Button size="sm" disabled={offset === 0} onClick={() => setOffset(offset - PAGE)}>Previous</Button>
          <Button size="sm" disabled={offset + PAGE >= items.length} onClick={() => setOffset(offset + PAGE)}>Next</Button>
        </nav>
      )}
    </section>
  );
}

const STAMP = {
  match: ["ink", Check, "Match"],
  mismatch: ["caution", TriangleAlert, "Differs"],
  missing_left: ["quiet", CircleSlash, "Unpaired"],
  missing_right: ["quiet", CircleSlash, "Unpaired"],
} as const;

function Pair({ it, byId, leftName, rightName }: { it: ReconciliationItem; byId: Map<string, InvoiceSummary>; leftName: string; rightName: string }) {
  const [tone, icon, word] = STAMP[it.outcome];
  const diffs = Object.entries(it.diffs);
  return (
    <tbody className="border-t border-rule first-of-type:border-t-0">
      <tr className="align-top">
        <th scope="rowgroup" className="px-3 py-2.5 text-left font-normal">
          <Stamp tone={tone} icon={icon}>{word}</Stamp>
        </th>
        {/* Notes go under the invoice they are about: the one-sided one, or the left of a pair. */}
        <Side id={it.left_id} inv={it.left_id ? byId.get(it.left_id) : undefined} notes={it.left_id ? it.notes.map((n) => noteText(n, leftName)) : []} />
        <Side id={it.right_id} inv={it.right_id ? byId.get(it.right_id) : undefined} notes={it.left_id ? [] : it.notes.map((n) => noteText(n, rightName))} />
      </tr>
      {diffs.map(([field, [l, r]]) => {
        const money = MONEY.has(field);
        const gap = money ? diffAmounts(l, r) : null;
        return (
          <tr key={field} className="text-meta [&>*]:!border-t-0">
            <th scope="row" className="py-1 pr-3 pl-8 text-left font-normal text-ink-3">{DIFF_LABELS[field] ?? field.replaceAll("_", " ")}</th>
            <td className={cn("px-3 py-1 font-medium text-ink", money && "text-right tabular-nums")}>{value(field, l)}</td>
            <td className={cn("px-3 py-1 font-medium text-ink", money && "text-right tabular-nums")}>
              {value(field, r)}{gap && <span className="ml-2 font-normal text-ink-3">{gap}</span>}
            </td>
          </tr>
        );
      })}
      {diffs.length > 0 && <tr aria-hidden className="[&>*]:!border-t-0"><td colSpan={3} className="h-1.5" /></tr>}
    </tbody>
  );
}

function noteText(note: string, file: string): string {
  if (note === "duplicate_on_side") return `This invoice number appears more than once in ${file}. The first one was paired; this copy was left unpaired.`;
  return `Note: ${note.replaceAll("_", " ")}.`;
}

function Side({ id, inv, notes }: { id: string | null; inv: InvoiceSummary | undefined; notes: string[] }) {
  if (!id) return <td className="px-3 py-2.5 text-meta text-ink-3">Not in this file</td>;
  const detail = inv && [inv.supplier_name, inv.total !== null && `${inv.currency ?? ""} ${fmtMoney(inv.total)}`.trim()].filter(Boolean).join(", ");
  return (
    <td className="px-3 py-2.5">
      <Link href={invoicePath(id)} className={cn("font-medium underline-offset-2 hover:underline focus-visible:underline", inv?.invoice_number ? "text-ink" : "text-ink-2")}>
        {inv ? inv.invoice_number ?? "No invoice number" : "Open invoice"}
      </Link>
      {detail && <div className="mt-0.5 truncate text-xs text-ink-3" title={detail}>{detail}</div>}
      {notes.map((n) => <p key={n} className="mt-1.5 max-w-xl text-meta text-caution">{n}</p>)}
    </td>
  );
}
