"use client";
import { ArrowRight, X } from "lucide-react";
import { useEffect, useRef } from "react";
import { ApiError } from "@/lib/api";
import { errorMessage } from "@/lib/errors";
import { fieldPathLabel } from "@/lib/labels";
import { useInvoiceHistory } from "@/lib/queries";
import { fmtDateTime, fmtDuration, fmtInt, fmtUsd } from "@/lib/utils";
import { Button } from "./ui/button";
import { closeOnBackdrop, SkeletonRows } from "./ui/kit";

const ACTION = { approve: "Approved", reject: "Rejected", correct: "Corrected" } as const;

/** Decisions, corrections and extraction runs, newest first, in a native <dialog> pinned to the right edge. */
export function HistoryDrawer({ invoiceId, open, onClose }: { invoiceId: string; open: boolean; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const history = useInvoiceHistory(invoiceId, open);
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) d.showModal?.();
    if (!open && d.open) d.close();
  }, [open]);

  const h = history.data;
  // every save is also a "correct" decision; the Corrections table below already lists those
  const decisions = h?.decisions?.filter((x) => x.action !== "correct");
  return (
    <dialog ref={ref} onClose={onClose} onClick={closeOnBackdrop(onClose)} aria-labelledby="history-h"
      className="fixed inset-y-0 left-auto right-0 m-0 h-dvh max-h-none w-[min(40rem,100vw)] max-w-none border-l border-rule bg-sheet p-0 text-ink shadow-lg">
      <div className="flex h-14 items-center gap-3 border-b border-rule px-5">
        <h2 id="history-h" className="flex-1 text-base font-medium">History</h2>
        <Button size="sm" variant="ghost" aria-label="Close history" onClick={onClose} className="w-7 px-0"><X aria-hidden strokeWidth={1.5} /></Button>
      </div>
      <div className="flex flex-col gap-6 p-5">
        {history.isPending && open ? <SkeletonRows label="Loading history" cols={3} rows={4} />
          : history.isError ? <p role="alert" className="text-meta text-alert">{errorMessage(history.error instanceof ApiError ? history.error.code : "network")}</p>
          : h && (
          <>
            {decisions && (
              <section aria-labelledby="dec-h" className="flex flex-col gap-2">
                <h3 id="dec-h" className="text-section font-medium">Decisions</h3>
                {decisions.length === 0 ? <p className="text-meta text-ink-3">No one has approved or rejected this invoice.</p> : (
                  <ul className="flex flex-col text-meta">
                    {decisions.map((d, i) => (
                      <li key={i} className="flex items-baseline gap-3 border-b border-rule py-2 last:border-b-0">
                        <span className="w-20 shrink-0 font-medium text-ink">{ACTION[d.action] ?? d.action}</span>
                        <span className="min-w-0 flex-1 text-ink-2">
                          <span className="block truncate" title={d.user_email ?? undefined}>by {d.user_email ?? "a deleted user"}</span>
                          {d.reason && <span className="block text-ink">Reason: {d.reason}</span>}
                        </span>
                        <span className="whitespace-nowrap text-ink-2">{fmtDateTime(d.created_at)}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            )}
            <section aria-labelledby="corr-h" className="flex flex-col gap-2">
              <h3 id="corr-h" className="text-section font-medium">Corrections</h3>
              {h.corrections.length === 0 ? <p className="text-meta text-ink-3">No one has corrected this invoice.</p> : (
                <table className="ledger w-full border-collapse text-left text-meta">
                  <thead className="text-ink-3">
                    <tr><th scope="col" className="h-8 w-36 pr-3 font-medium">Field</th><th scope="col" className="pr-3 font-medium">Change</th><th scope="col" className="text-right font-medium">When</th></tr>
                  </thead>
                  <tbody>
                    {h.corrections.map((c, i) => (
                      <tr key={i} className="align-top">
                        <td className="py-2 pr-3 text-ink-2">{fieldPathLabel(c.field_path)}</td>
                        <td className="py-2 pr-3">
                          {c.old_value === c.new_value ? (
                            // contracts §9 confirm: a correction with old == new means "checked and right"
                            <span className="text-ink">Confirmed as read: {c.new_value ?? "empty"}</span>
                          ) : (
                          <span className="inline-flex flex-wrap items-center gap-x-1.5">
                            {c.old_value === null ? <span className="text-ink-3">Empty</span> : <del className="text-ink-3">{c.old_value}</del>}
                            <ArrowRight aria-hidden size={14} strokeWidth={1.5} className="text-ink-3" /><span className="sr-only">changed to</span>
                            {c.new_value === null ? <span className="text-ink">Cleared</span> : <ins className="text-ink no-underline">{c.new_value}</ins>}
                          </span>
                          )}
                          <span className="block truncate text-xs text-ink-3" title={c.user_email}>by {c.user_email}</span>
                        </td>
                        <td className="whitespace-nowrap py-2 text-right text-ink-2">{fmtDateTime(c.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </section>
            <section aria-labelledby="runs-h" className="flex flex-col gap-2">
              <h3 id="runs-h" className="text-section font-medium">Extraction runs</h3>
              {h.runs.length === 0 ? <p className="text-meta text-ink-3">No model runs: the values came straight from spreadsheet cells.</p> : (
                <table className="ledger w-full border-collapse text-left text-meta">
                  <thead className="text-ink-3">
                    <tr>
                      <th scope="col" className="h-8 pr-3 font-medium">Model</th><th scope="col" className="pr-3 font-medium">Prompt</th>
                      <th scope="col" className="pr-3 text-right font-medium">Tokens in</th><th scope="col" className="pr-3 text-right font-medium">Tokens out</th><th scope="col" className="pr-3 text-right font-medium">Cost</th>
                      <th scope="col" className="pr-3 text-right font-medium">Took</th><th scope="col" className="text-right font-medium">When</th>
                    </tr>
                  </thead>
                  <tbody>
                    {h.runs.map((r) => (
                      <tr key={r.id}>
                        <td className="py-2 pr-3"><div className="text-ink">{r.model}</div><div className="text-xs text-ink-3">{r.provider === "local" ? "Local" : r.provider === "claude" ? "Cloud" : r.provider}</div></td>
                        <td className="py-2 pr-3 text-ink-2" title="First 12 characters of the prompt file's SHA-256">{r.prompt_version}</td>
                        <td className="whitespace-nowrap py-2 pr-3 text-right text-ink-2">{fmtInt(r.usage.input_tokens)}</td>
                        <td className="whitespace-nowrap py-2 pr-3 text-right text-ink-2">{fmtInt(r.usage.output_tokens)}</td>
                        <td className="whitespace-nowrap py-2 pr-3 text-right text-ink-2">{r.usage.cost_usd !== null ? fmtUsd(r.usage.cost_usd) : r.provider === "local" ? "Local, none" : "Not recorded"}</td>
                        <td className="whitespace-nowrap py-2 pr-3 text-right text-ink-2">{fmtDuration(r.usage.latency_ms)}</td>
                        <td className="whitespace-nowrap py-2 text-right text-ink-2">{fmtDateTime(r.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </section>
          </>
        )}
      </div>
    </dialog>
  );
}
