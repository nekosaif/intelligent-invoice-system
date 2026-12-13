"use client";
import { useEffect, useId, useRef, useState } from "react";
import { Button } from "./ui/button";
import { closeOnBackdrop } from "./ui/kit";

const REASONS = ["Not an invoice", "Duplicate", "Unreadable", "Wrong page range"] as const;

/** Why an invoice is rejected, so rejected invoices can be told apart later (sent as the decision's reason). */
export function RejectDialog({ open, onClose, onReject }: { open: boolean; onClose: () => void; onReject: (reason: string) => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
  const [choice, setChoice] = useState<string>(REASONS[0]);
  const [other, setOther] = useState("");
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) { setChoice(REASONS[0]); setOther(""); d.showModal?.(); }
    if (!open && d.open) d.close();
  }, [open]);
  const reason = choice === "Other" ? other.trim() : choice;
  return (
    <dialog ref={ref} onClose={onClose} onClick={closeOnBackdrop(onClose)} aria-labelledby={`${id}-t`}
      className="m-auto w-[min(26rem,calc(100vw-2rem))] rounded-xl border border-rule bg-sheet p-0 text-ink shadow-lg">
      <form onSubmit={(e) => { e.preventDefault(); if (reason) onReject(reason.slice(0, 500)); }} className="flex flex-col gap-4 p-5">
        <h2 id={`${id}-t`} className="text-base font-medium">Reject this invoice</h2>
        <fieldset className="flex flex-col gap-1.5 text-sm">
          <legend className="mb-1 text-meta text-ink-2">Reason</legend>
          {[...REASONS, "Other"].map((r) => (
            <label key={r} className="flex items-center gap-2">
              <input type="radio" name={`${id}-r`} value={r} checked={choice === r} onChange={() => setChoice(r)} className="accent-ledger" />{r}
            </label>
          ))}
          {choice === "Other" && (
            <input aria-label="Other reason" value={other} onChange={(e) => setOther(e.target.value)} maxLength={500} autoFocus
              className="ml-6 h-8 rounded-md border border-rule-strong px-2 text-meta focus-visible:border-ledger focus-visible:outline-2 focus-visible:outline-ledger/30" />
          )}
        </fieldset>
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={!reason}>Reject</Button>
        </div>
      </form>
    </dialog>
  );
}
