"use client";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ChevronLeft, ChevronRight, History, Pencil } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { errorMessage } from "@/lib/errors";
import { INVOICE_NOTES, issueLine, issueSentence, noteSentence } from "@/lib/issues";
import { DOC_TYPE_LABELS, FIELD_LABELS, fieldPathLabel } from "@/lib/labels";
import { fmtMoney } from "@/lib/money";
import { invoicePath, roleAllows, useFile, useInvoice, useInvoiceHistory, useInvoiceList, useMe } from "@/lib/queries";
import { shortcutAllowed, useShortcutsOn } from "@/lib/shortcuts";
import type { Evidence, FieldName, InvoiceDetail, InvoicePatch, Issue } from "@/lib/types";
import { confirmLeave, guardClick, useUnsavedGuard } from "@/lib/unsaved";
import { fmtDateTime, fmtInt, fmtTime } from "@/lib/utils";
import { CompareDialog } from "./compare-dialog";
import { FIELD_ORDER, FieldForm, type Pending } from "./field-form";
import { HistoryDrawer } from "./history-drawer";
import { IssueList, issueTarget } from "./issue-list";
import { Kbd } from "./kbd";
import { LineItems } from "./line-items";
import { PageViewer, type FieldBoxes } from "./page-viewer";
import { RejectDialog } from "./reject-dialog";
import { ReviewStatusStamp } from "./stamp";
import { Button } from "./ui/button";
import { EmptyState, LoadFailed, Notice } from "./ui/kit";

const NO_PAGES: InvoiceDetail["pages"] = [];
type Focus = { field: FieldName } | { line: number } | null;
type Next = { id: string; pos: number } | "end" | null;
type Save = { patch: InvoicePatch; version: number; what: string; detail: string; thenApprove?: boolean };
type Decision = { action: "approve" | "reject"; version: number; reason?: string; next: Next };
const LINE_COLS = ["description", "quantity", "unit_price", "amount"] as const;

/** A queue the reviewer is working through: the list's query string and this invoice's place in it. */
export interface QueueContext { qs: string; pos: number }
export const queueHref = (id: string, q: QueueContext) => `${invoicePath(id)}?queue=${encodeURIComponent(q.qs)}&pos=${q.pos}`;

// The status line ("Approved KFM-2026-1187") carried to the next invoice of a queue.
let flash: string | null = null;

/**
 * What a save changes, for the status line ("total, line 4 amount") and, with values, for the
 * conflict message ("total (1284.00), line 4 amount (420.00)"), so nobody has to remember what was lost.
 */
function describe(patch: InvoicePatch, before: InvoiceDetail, withValues: boolean): string {
  const show = (label: string, v: string | null) => label + (withValues ? ` (${v ?? "empty"})` : "");
  const parts = Object.entries(patch.fields ?? {}).map(([k, v]) => show(FIELD_LABELS[k as FieldName].toLowerCase(), v));
  for (const li of patch.line_items ?? []) {
    const old = before.line_items.find((o) => o.position === li.position);
    for (const c of LINE_COLS) if (li[c] !== old?.[c]) parts.push(show(fieldPathLabel(`line_items[${li.position}].${c}`).toLowerCase(), li[c]));
  }
  for (const f of patch.confirm ?? []) parts.push(`${fieldPathLabel(f).toLowerCase()} as read`);
  return parts.join(", ") || "the line items";
}

const isOpen = (i: Issue) => !i.resolved_at;
const plural = (n: number, one: string) => `${n} ${one}${n === 1 ? "" : "s"}`;

export function ReviewScreen({ id, queue }: { id: string; queue?: QueueContext | null }) {
  const inv = useInvoice(id);
  const me = useMe();
  const qc = useQueryClient();
  const router = useRouter();
  const keysOn = useShortcutsOn();
  const [focus, setFocus] = useState<Focus>(null);
  const [pageNo, setPageNo] = useState<number | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [comparing, setComparing] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [status, setStatus] = useState(() => flash ?? "");
  useEffect(() => { flash = null; }, []);
  // Unsaved edits of each section. A save sends both, since the new version clears every draft.
  const pending = useRef<{ fields: Pending | null; lines: Pending | null }>({ fields: null, lines: null });
  const onFieldsPending = useCallback((p: Pending | null) => { pending.current.fields = p; }, []);
  const onLinesPending = useCallback((p: Pending | null) => { pending.current.lines = p; }, []);
  const unsaved = useCallback(() => !!(pending.current.fields || pending.current.lines), []);
  const inFlight = useRef(false); // set before the mutation re-renders, so a fast second Enter is caught too

  // Links (here and in the nav), browser back and closing the tab all ask first while drafts exist.
  useUnsavedGuard(unsaved);

  const d = inv.data;
  const file = useFile(d?.file_id ?? "", !!d);
  const decided = d?.review_status === "approved" || d?.review_status === "rejected";
  const history = useInvoiceHistory(id, historyOpen || decided);
  // The queue around this invoice: the one before, this one, the one after.
  const win = useInvoiceList(queue?.qs ?? "", 3, Math.max(0, (queue?.pos ?? 0) - 1), !!queue);
  const winItems = win.data?.items ?? [];
  const here = winItems.findIndex((x) => x.id === id);
  const prevItem = here > 0 ? winItems[here - 1] : undefined;
  const nextItem = here >= 0 ? winItems[here + 1] : undefined;
  // a decided invoice leaves the queue (review_status=needs_review), so the next one moves up into this position;
  // in any other list it stays, and the next one is one further on
  const leaves = new URLSearchParams(queue?.qs).get("review_status") === "needs_review";
  const nextAfterDecision: Next = !queue ? null : nextItem ? { id: nextItem.id, pos: leaves ? queue.pos : queue.pos + 1 } : "end";

  const decide = useMutation({
    // If-Match (ruling R45): nobody approves values that changed after their page loaded.
    mutationFn: ({ action, version, reason }: Decision) => api.post<InvoiceDetail>(`${invoicePath(id)}/${action}`, reason ? { reason } : undefined, { version }),
    onSuccess: (r, { action, next }) => {
      qc.setQueryData(["invoice", id], r);
      void qc.invalidateQueries({ queryKey: ["invoice", id, "history"] });
      void qc.invalidateQueries({ queryKey: ["invoices"] }); // the queue and its count
      setProblem(null);
      const word = action === "approve" ? "Approved" : "Rejected";
      setStatus(word);
      if (!queue || next === null) return;
      flash = `${word} ${r.invoice_number ?? "the previous invoice"}`;
      if (next === "end") router.push(`/review?${queue.qs}`);
      else router.push(queueHref(next.id, { qs: queue.qs, pos: next.pos }));
    },
    onError: (e, { action }) => {
      const code = e instanceof ApiError ? e.code : "network";
      setStatus("");
      if (code === "version_conflict") {
        void qc.invalidateQueries({ queryKey: ["invoice", id] });
        setProblem(`${errorMessage(code)} The invoice was not ${action === "approve" ? "approved" : "rejected"}. Check the new values, then ${action} again if it is still right.`);
      } else setProblem(errorMessage(code));
    },
  });

  // Read-only until the role is known, so Approve and Reject never flash for a viewer. The server enforces roles.
  const reviewer = roleAllows(me.data?.role, "reviewer");
  // S11: an approved invoice is locked until the reviewer chooses to edit it; saving a change sends it back to review
  const locked = !!d && (d.review_status === "approved" || d.review_status === "auto_approved") && !editing;
  const readOnly = !reviewer || locked;
  const deciding = decide.isPending;
  const docPages = d?.pages ?? NO_PAGES;

  /** The element a field path or line path is edited in. */
  const elementFor = useCallback((target: string): HTMLElement | null => {
    // rules.py sends lines_sum_mismatch and lines_tax_inclusive with a bare "line_items": the first line's amount
    if (target === "line_items") return d?.line_items.length ? document.getElementById("line-0-amount") : null;
    const line = issueLine({ field: target, details: {} });
    if (line && d) {
      const idx = d.line_items.findIndex((li) => li.position === line.position);
      return document.getElementById(`line-${idx}-${line.column ?? "description"}`);
    }
    return document.getElementById(`field-${target}`);
  }, [d]);
  const goTo = useCallback((target: string) => elementFor(target)?.focus(), [elementFor]);

  /** Fields and lines with open issues, in screen order, for focus-on-open and the . and , keys. */
  const issueTargets = useCallback((x: InvoiceDetail, severities: Issue["severity"][]) => {
    const order = (t: string) => { const l = issueLine({ field: t, details: {} }); return l ? 100 + l.position : t === "line_items" ? 100 : FIELD_ORDER.indexOf(t as FieldName); };
    const targets = x.issues.filter((i) => isOpen(i) && severities.includes(i.severity)).map(issueTarget)
      .filter((t): t is string => !!t && (t.startsWith("line_items") || FIELD_ORDER.includes(t as FieldName)));
    return [...new Set(targets)].sort((a, b) => order(a) - order(b));
  }, []);

  /** Approve with the rules a person needs: errors are fixed first (no call, focus the first), warnings are acknowledged. */
  const approve = (target: InvoiceDetail, fromChord = false) => {
    if (inFlight.current) return;
    if (!fromChord && unsaved()) { setStatus(""); setProblem("You have unsaved changes. Save them with Enter or discard them before you approve."); return; }
    const errors = target.issues.filter((i) => isOpen(i) && i.severity === "error");
    if (errors.length) {
      setProblem(null);
      setStatus(`Fix the ${plural(errors.length, "open error")} before approving`);
      const t = issueTarget(errors[0]!);
      if (t) requestAnimationFrame(() => goTo(t));
      return;
    }
    const warnings = target.issues.filter((i) => isOpen(i) && i.severity === "warning");
    // S2: approving over open warnings is a recorded choice, never a stray keypress
    if (warnings.length && !window.confirm(`Approve with ${plural(warnings.length, "open warning")}?\n\n${warnings.map((w) => `• ${issueSentence(w, target)}`).join("\n")}`)) return;
    decide.mutate({ action: "approve", version: target.version, next: nextAfterDecision });
  };

  const save = useMutation({
    mutationFn: ({ patch, version }: Save) => api.patch<InvoiceDetail>(invoicePath(id), patch, { version }),
    onSuccess: (r, { what, thenApprove }) => {
      qc.setQueryData(["invoice", id], r);
      void qc.invalidateQueries({ queryKey: ["invoice", id, "history"] });
      void qc.invalidateQueries({ queryKey: ["invoices"] });
      setProblem(null);
      setStatus(`Saved ${what} at ${fmtTime(new Date().toISOString())}`);
      if (thenApprove) { inFlight.current = false; approve(r, true); } // the chord: approve the version this save returned
    },
    onError: (e, { detail }) => {
      const code = e instanceof ApiError ? e.code : "network";
      setStatus("");
      if (code === "version_conflict") {
        void qc.invalidateQueries({ queryKey: ["invoice", id] });
        setProblem(`${errorMessage(code)} Your change to ${detail} was not saved. Check the new values and enter it again if it is still right.`);
      } else setProblem(errorMessage(code));
    },
    onSettled: () => { inFlight.current = false; },
  });
  const saving = save.isPending;

  // the page before and after the document, so a doubtful split can be checked against its neighbours
  const pageCount = file.data?.page_count ?? 0;
  const first = docPages[0], last = docPages[docPages.length - 1];
  const before = first && first.page_no > 1 ? [{ ...first, page_no: first.page_no - 1 }] : [];
  const after = last && last.page_no < pageCount ? [{ ...last, page_no: last.page_no + 1 }] : [];
  const viewerPages = docPages.length ? [...before, ...docPages, ...after] : docPages;
  const outside = new Set([...before, ...after].map((p) => p.page_no));
  const shownPage = viewerPages.some((p) => p.page_no === pageNo) ? pageNo : (docPages[0]?.page_no ?? null);
  const evidence: Evidence[] = !d || !focus ? [] : "field" in focus ? (d.field_meta[focus.field]?.evidence ?? []) : (d.line_items[focus.line]?.meta.evidence ?? []);
  const focusLabel = !focus || !d ? undefined : "field" in focus ? FIELD_LABELS[focus.field] : `Line ${d.line_items[focus.line]?.position ?? focus.line + 1}`;

  function focusOn(next: Focus, ev: Evidence[]) {
    setFocus(next);
    const on = ev.find((e) => e.page_no !== null && docPages.some((p) => p.page_no === e.page_no));
    if (on && !ev.some((e) => e.page_no === shownPage)) setPageNo(on.page_no); // jump only when nothing is on the shown page
  }

  // M3: on open, put the reviewer in the first field that needs them (an error before a warning).
  const focusedOnOpen = useRef(false);
  useEffect(() => {
    if (!d || focusedOnOpen.current || readOnly) return;
    focusedOnOpen.current = true;
    const t = issueTargets(d, ["error"])[0] ?? issueTargets(d, ["warning"])[0];
    // only if the reviewer has not already put themselves somewhere
    if (t) requestAnimationFrame(() => { if (!document.activeElement || document.activeElement === document.body) goTo(t); });
  }, [d, readOnly, issueTargets, goTo]);

  const startReject = () => {
    if (unsaved()) { setStatus(""); setProblem("You have unsaved changes. Save them with Enter or discard them before you reject."); return; }
    setRejecting(true);
  };

  /** Both sections' drafts plus `part` as one patch, or why they cannot be sent. */
  function combined(part?: InvoicePatch): { patch: InvoicePatch; bad: string | null } | null {
    const { fields, lines } = pending.current;
    const parts = [fields, lines].filter((p): p is Pending => !!p);
    if (!parts.length && !part) return null;
    const bad = parts.find((p) => !p.ok);
    return { patch: Object.assign({}, ...parts.map((p) => p.patch), part), bad: bad ? `${bad === fields ? "A field" : "A line item"} has a value that is not a valid format. Fix or undo it, then save again.` : null };
  }

  const onSave = (part: InvoicePatch | undefined, version: number, thenApprove = false) => {
    if (!d || inFlight.current || deciding) return; // one write at a time; a second would carry the old version
    const all = combined(part);
    if (!all) return;
    if (all.bad) { setProblem(all.bad); return; }
    inFlight.current = true;
    setProblem(null);
    save.mutate({ patch: all.patch, version, what: describe(all.patch, d, false), detail: describe(all.patch, d, true), thenApprove });
  };

  /** Ctrl/Cmd+Enter: save what is pending, then approve, then the next invoice of the queue. Works inside a field. */
  const chord = () => {
    if (!d || readOnly || deciding || saving) return;
    if (d.review_status === "approved") { if (combined()) onSave(undefined, d.version); return; } // already approved: just save the edit
    if (combined()) onSave(undefined, d.version, true);
    else approve(d, true);
  };

  function step(to: "prev" | "next") {
    const item = to === "prev" ? prevItem : nextItem;
    if (!queue || !item || !confirmLeave()) return;
    router.push(queueHref(item.id, { qs: queue.qs, pos: Math.max(0, queue.pos + (to === "prev" ? -1 : 1)) }));
  }

  // Keys. Chords work anywhere; single keys only when shortcuts are on and nobody is typing (lib/shortcuts.ts).
  const keys = useRef<(e: KeyboardEvent) => void>(() => undefined);
  useEffect(() => {
    keys.current = (e: KeyboardEvent) => {
      if (!d) return;
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.isComposing && !document.querySelector("dialog[open]")) { e.preventDefault(); chord(); return; }
      if (!shortcutAllowed(e)) return;
      const k = e.key.toLowerCase();
      const idx = viewerPages.findIndex((p) => p.page_no === shownPage);
      if (k === "a" && !readOnly && !deciding && d.review_status !== "approved") approve(d);
      else if (k === "r" && !readOnly && !deciding && d.review_status !== "rejected") startReject();
      else if (k === "e" && locked && reviewer) setEditing(true);
      else if (k === "h") setHistoryOpen(true);
      else if (k === "[" && idx > 0) setPageNo(viewerPages[idx - 1]!.page_no);
      else if (k === "]" && idx >= 0 && idx < viewerPages.length - 1) setPageNo(viewerPages[idx + 1]!.page_no);
      else if (k === "n" && nextItem) step("next");
      else if (k === "p" && prevItem) step("prev");
      else if (k === "." || k === ",") {
        const targets = issueTargets(d, ["error", "warning", "info"]);
        if (!targets.length) return;
        const now = targets.findIndex((t) => elementFor(t) === document.activeElement);
        const i = now === -1 ? (k === "." ? 0 : targets.length - 1) : (now + (k === "." ? 1 : -1) + targets.length) % targets.length;
        goTo(targets[i]!);
      } else return;
      e.preventDefault();
    };
  });
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => keys.current(e);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  if (inv.isPending) return <ReviewSkeleton />;
  if (!d) {
    if (inv.error instanceof ApiError && inv.error.status === 404) {
      return <EmptyState title="Invoice not found" href="/review" action="Back to the review queue">It may have been deleted, or the link is wrong.</EmptyState>;
    }
    return <><title>Invoice – Docintel</title><LoadFailed message={errorMessage(inv.error instanceof ApiError ? inv.error.code : "network")} onRetry={() => void inv.refetch()} retrying={inv.isFetching} /></>;
  }

  const title = d.invoice_number ?? "No invoice number";
  const docType = DOC_TYPE_LABELS[d.document.doc_type] ?? d.document.doc_type;
  const meta = [
    d.total !== null && `${d.currency ?? ""} ${fmtMoney(d.total)}`.trim(),
    docType,
    docPages.length === 0 ? "from a spreadsheet row" : d.document.page_from === d.document.page_to ? `page ${d.document.page_from} of the file` : `pages ${d.document.page_from}–${d.document.page_to} of the file`,
  ].filter(Boolean).join(", ");
  const openErrors = d.issues.filter((i) => isOpen(i) && i.severity === "error").length;
  const lastDecision = decided ? history.data?.decisions?.find((x) => x.action === (d.review_status === "approved" ? "approve" : "reject")) : undefined;
  const invoiceNote = [...new Set(Object.values(d.field_meta).flatMap((m) => m?.notes ?? []).filter((n) => INVOICE_NOTES.has(n)))];
  const docNo = file.data ? file.data.documents.findIndex((x) => x.id === d.document.id) : -1;
  const back = queue
    ? { href: `/review?${queue.qs}`, text: "Review queue" }
    : { href: `/files/${encodeURIComponent(d.file_id)}`, text: file.data ? `${file.data.original_name}${docNo >= 0 && file.data.documents.length > 1 ? `, document ${docNo + 1} of ${file.data.documents.length}` : ""}` : "File" };
  const all: FieldBoxes[] = [
    ...FIELD_ORDER.map((n) => ({ key: n, label: FIELD_LABELS[n], evidence: d.field_meta[n]?.evidence ?? [] })),
    ...d.line_items.map((li, i) => ({ key: `line:${i}`, label: `Line ${li.position}`, evidence: li.meta.evidence })),
  ];
  const pick = (key: string) => document.getElementById(key.startsWith("line:") ? `line-${key.slice(5)}-description` : `field-${key}`)?.focus();
  const reject = (reason: string) => decide.mutate({ action: "reject", version: d.version, reason, next: nextAfterDecision });

  return (
    <div className="flex flex-col gap-4">
      <title>{`${title} – Docintel`}</title>
      <div>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <Link href={back.href} onClick={guardClick} className="inline-flex min-w-0 items-center gap-1 text-meta text-ink-2 hover:text-ink">
            <ArrowLeft aria-hidden size={14} strokeWidth={1.5} className="shrink-0" /><span className="truncate">{back.text}</span>
          </Link>
          {queue && win.data && here >= 0 && (
            <nav aria-label="Queue" className="ml-auto flex items-center gap-1 text-meta text-ink-2">
              <Button size="sm" variant="ghost" aria-label="Previous in queue" aria-keyshortcuts="p" disabled={!prevItem} onClick={() => step("prev")} className="w-7 px-0"><ChevronLeft aria-hidden strokeWidth={1.5} /></Button>
              <span>{fmtInt(queue.pos + 1)} of {fmtInt(win.data.total)}</span>
              <Button size="sm" variant="ghost" aria-label="Next in queue" aria-keyshortcuts="n" disabled={!nextItem} onClick={() => step("next")} className="w-7 px-0"><ChevronRight aria-hidden strokeWidth={1.5} /></Button>
            </nav>
          )}
        </div>
        <div className="mt-2 flex flex-wrap items-start gap-x-4 gap-y-3">
          <div className="min-w-0 flex-1 basis-72">
            <div className="flex min-w-0 flex-nowrap items-center gap-3">
              <h1 className="min-w-0 truncate text-xl font-medium" title={title}>{title}</h1>
              <span className="shrink-0"><ReviewStatusStamp status={d.review_status} /></span>
            </div>
            <p className="mt-1 text-meta text-ink-3">
              {d.supplier_name
                ? <Link href={`/search?supplier=${encodeURIComponent(d.supplier_name)}&mode=hybrid`} onClick={guardClick} className="underline-offset-2 hover:text-ink hover:underline" title="This supplier's other invoices">{d.supplier_name}</Link>
                : "Supplier unknown"}
              {meta && `, ${meta}`}
            </p>
            {lastDecision && <p className="mt-0.5 text-xs text-ink-3">{d.review_status === "approved" ? "Approved" : "Rejected"} by {lastDecision.user_email}, {fmtDateTime(lastDecision.created_at)}{lastDecision.reason && `. Reason: ${lastDecision.reason}`}</p>}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <p role="status" className="mr-2 text-meta text-ink-2">{saving ? "Saving" : status}</p>
            <Button aria-keyshortcuts="h" onClick={() => setHistoryOpen(true)}>
              <History aria-hidden strokeWidth={1.5} />History{keysOn && <Kbd aria-hidden>H</Kbd>}
            </Button>
            {reviewer && (
              <>
                {locked && <Button aria-keyshortcuts="e" onClick={() => setEditing(true)}><Pencil aria-hidden strokeWidth={1.5} />Edit{keysOn && <Kbd aria-hidden>E</Kbd>}</Button>}
                {openErrors > 0 && <span className="text-meta text-alert">{plural(openErrors, "error")} open</span>}
                <Button aria-keyshortcuts="r" disabled={deciding || saving || d.review_status === "rejected"} onClick={startReject}>Reject{keysOn && <Kbd aria-hidden>R</Kbd>}</Button>
                <Button variant="primary" aria-keyshortcuts="a Control+Enter" disabled={deciding || saving || d.review_status === "approved"} onClick={() => approve(d)}>
                  Approve{keysOn && <Kbd aria-hidden className="border-white/40 bg-transparent text-white/90">A</Kbd>}
                </Button>
              </>
            )}
          </div>
        </div>
      </div>

      {problem && <Notice tone="alert">{problem}</Notice>}
      {invoiceNote.length > 0 && <Notice tone="caution" role="status">{invoiceNote.map(noteSentence).join(" ")}</Notice>}
      {reviewer && locked && (
        <p className="text-meta text-ink-2">This invoice is {d.review_status === "approved" ? "approved" : "auto-approved"}, so its values are locked. Choose Edit to change one; saving a change sends it back to review.</p>
      )}
      {reviewer && editing && (d.review_status === "approved" || d.review_status === "auto_approved") && (
        <Notice tone="caution" role="status">Saving a change will return this invoice to review.</Notice>
      )}

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(24rem,30rem)] xl:grid-cols-[minmax(0,1fr)_minmax(28rem,36rem)]">
        {/* sticky beside the form from lg; on a phone it stacks above the form and scrolls away, so it never covers the field in focus */}
        <div className="h-[60dvh] overflow-hidden rounded-lg border border-rule bg-sheet lg:sticky lg:top-6 lg:h-[calc(100dvh-3rem)]">
          <PageViewer fileId={d.document.file_id} pages={viewerPages} pageNo={shownPage} onPageChange={setPageNo} evidence={evidence} label={focusLabel}
            outside={outside} all={all} onPick={pick} />
        </div>
        <div className="flex min-w-0 flex-col gap-6">
          <IssueList issues={d.issues} invoice={d} onSelect={goTo} onCompare={setComparing}
            splitHref={docPages.length ? `/files/${encodeURIComponent(d.file_id)}?split=${d.document.page_from}` : undefined} />
          <section aria-labelledby="fields-h" className="flex flex-col gap-1">
            <h2 id="fields-h" className="text-section font-medium">Fields</h2>
            <FieldForm invoice={d} readOnly={readOnly} saving={saving || deciding} canConfirm={!readOnly} onSave={(p, v) => onSave(p, v)} onPending={onFieldsPending}
              onFocusField={(n) => focusOn({ field: n }, d.field_meta[n]?.evidence ?? [])} />
          </section>
          <section aria-labelledby="lines-h" className="flex flex-col gap-2">
            <h2 id="lines-h" className="text-section font-medium">Line items</h2>
            <LineItems invoice={d} readOnly={readOnly} saving={saving || deciding} onSave={(p, v) => onSave(p, v)} onPending={onLinesPending}
              onFocusRow={(i) => focusOn({ line: i }, d.line_items[i]?.meta.evidence ?? [])} />
          </section>
          <Legend keysOn={keysOn} reviewer={reviewer && !readOnly} queue={!!queue} pages={viewerPages.length > 1} locked={reviewer && locked} />
        </div>
      </div>
      <HistoryDrawer invoiceId={id} open={historyOpen} onClose={() => setHistoryOpen(false)} />
      <RejectDialog open={rejecting} onClose={() => setRejecting(false)} onReject={(reason) => { setRejecting(false); reject(reason); }} />
      {comparing && (
        <CompareDialog current={d} otherId={comparing} onClose={() => setComparing(null)} canReject={reviewer && d.review_status !== "rejected"}
          onRejectDuplicate={(reason) => { setComparing(null); reject(reason); }} />
      )}
    </div>
  );
}

function Legend({ keysOn, reviewer, queue, pages, locked }: { keysOn: boolean; reviewer: boolean; queue: boolean; pages: boolean; locked: boolean }) {
  return (
    <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-ink-3">
      <span><Kbd>Tab</Kbd> next field</span><span><Kbd>Enter</Kbd> save</span><span><Kbd>Esc</Kbd> undo, then leave the field</span>
      {reviewer && <span><Kbd>Ctrl</Kbd> <Kbd>Enter</Kbd> save, approve{queue ? " and next" : ""}</span>}
      {reviewer && <span><Kbd>Alt</Kbd> <Kbd>Y</Kbd> correct as read</span>}
      {keysOn && (
        <>
          {reviewer && <><span><Kbd>A</Kbd> approve</span><span><Kbd>R</Kbd> reject</span></>}
          {locked && <span><Kbd>E</Kbd> edit</span>}
          <span><Kbd>.</Kbd> <Kbd>,</Kbd> next issue</span>
          {queue && <span><Kbd>N</Kbd> <Kbd>P</Kbd> next invoice</span>}
          {pages && <span><Kbd>[</Kbd> <Kbd>]</Kbd> page</span>}
          {pages && <span><Kbd>+</Kbd> <Kbd>-</Kbd> <Kbd>0</Kbd> zoom</span>}
          <span><Kbd>H</Kbd> history</span>
        </>
      )}
    </p>
  );
}

/** The screen's frame while the invoice loads: the page panel and eight field rows, so nothing jumps. */
function ReviewSkeleton() {
  return (
    <div role="status" className="flex flex-col gap-4">
      <title>Invoice – Docintel</title>
      <span className="sr-only">Loading invoice</span>
      <div aria-hidden className="h-14"><span className="block h-3 w-24 rounded-sm bg-shade" /><span className="mt-3 block h-5 w-56 rounded-sm bg-shade" /></div>
      <div aria-hidden className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(24rem,30rem)] xl:grid-cols-[minmax(0,1fr)_minmax(28rem,36rem)]">
        <div className="h-[60dvh] rounded-lg border border-rule bg-sheet lg:h-[calc(100dvh-3rem)]" />
        <div className="flex flex-col gap-3">
          {Array.from({ length: 8 }, (_, i) => <div key={i} className="flex items-center gap-3 border-b border-rule py-2"><span className="h-3 w-24 rounded-sm bg-shade" /><span className="h-8 flex-1 rounded-md bg-shade" /></div>)}
        </div>
      </div>
    </div>
  );
}
