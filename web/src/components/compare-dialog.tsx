"use client";
import Link from "next/link";
import { useEffect, useRef } from "react";
import { FIELD_LABELS } from "@/lib/labels";
import { fmtMoney } from "@/lib/money";
import { invoicePath, useInvoice } from "@/lib/queries";
import type { FieldName, InvoiceDetail } from "@/lib/types";
import { guardClick } from "@/lib/unsaved";
import { cn } from "@/lib/utils";
import { FIELD_ORDER } from "./field-form";
import { ReviewStatusStamp } from "./stamp";
import { Button } from "./ui/button";
import { closeOnBackdrop } from "./ui/kit";

const MONEY = new Set<FieldName>(["subtotal", "tax", "total"]);

/** A possible duplicate next to this invoice, field by field, with the way to reject this one. */
export function CompareDialog({ current, otherId, onClose, canReject, onRejectDuplicate }: {
  current: InvoiceDetail; otherId: string; onClose: () => void; canReject: boolean; onRejectDuplicate: (reason: string) => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const other = useInvoice(otherId);
  useEffect(() => { const d = ref.current; if (d && !d.open) d.showModal?.(); }, []);
  const o = other.data;
  const show = (inv: InvoiceDetail, n: FieldName) => { const v = inv[n]; return v === null ? "None" : MONEY.has(n) ? fmtMoney(v) : v; };
  return (
    <dialog ref={ref} onClose={onClose} onClick={closeOnBackdrop(onClose)} aria-labelledby="cmp-h"
      className="m-auto w-[min(44rem,calc(100vw-2rem))] rounded-xl border border-rule bg-sheet p-0 text-ink shadow-lg">
      <div className="flex flex-col gap-4 p-5">
        <h2 id="cmp-h" className="text-base font-medium">Possible duplicate</h2>
        {!o ? <p role="status" className="text-meta text-ink-3">{other.isError ? "The other invoice could not be loaded." : "Loading the other invoice"}</p> : (
          <table className="ledger w-full border-collapse text-left text-meta">
            <thead className="text-ink-3">
              <tr><th scope="col" className="h-8 w-32 pr-3 font-medium"><span className="sr-only">Field</span></th><th scope="col" className="pr-3 font-medium">This invoice</th><th scope="col" className="font-medium">The earlier one</th></tr>
            </thead>
            <tbody>
              {FIELD_ORDER.map((n) => (
                <tr key={n}>
                  <th scope="row" className="py-1.5 pr-3 font-normal text-ink-2">{FIELD_LABELS[n]}</th>
                  <td className={cn("py-1.5 pr-3", show(current, n) !== show(o, n) && "font-medium text-caution")}>{show(current, n)}</td>
                  <td className="py-1.5">{show(o, n)}</td>
                </tr>
              ))}
              <tr><th scope="row" className="py-1.5 pr-3 font-normal text-ink-2">Review</th><td className="py-1.5 pr-3"><ReviewStatusStamp status={current.review_status} /></td><td className="py-1.5"><ReviewStatusStamp status={o.review_status} /></td></tr>
            </tbody>
          </table>
        )}
        <div className="flex flex-wrap items-center justify-end gap-2">
          <Link href={invoicePath(otherId)} onClick={guardClick} className="mr-auto text-meta text-ledger underline underline-offset-2 hover:text-ledger-deep">Open the earlier invoice</Link>
          <Button onClick={onClose}>Close</Button>
          {canReject && <Button variant="primary" disabled={!o} onClick={() => onRejectDuplicate(`Duplicate of ${o?.invoice_number ?? otherId}`)}>Reject this one as a duplicate</Button>}
        </div>
      </div>
    </dialog>
  );
}
