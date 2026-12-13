"use client";
import { X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { PAGE_DEFAULT } from "@/lib/bbox";
import { PageViewer } from "./page-viewer";
import { Button } from "./ui/button";
import { closeOnBackdrop } from "./ui/kit";

/** The pages of one document, for a document that has no invoice to open, or to look before opening one (Fable M4). */
export function PagesDialog({ fileId, from, to, start, title, onClose }: { fileId: string; from: number; to: number; start?: number; title: string; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [pageNo, setPageNo] = useState(start ?? from);
  useEffect(() => { const d = ref.current; if (d && !d.open) d.showModal?.(); }, []);
  // the image route needs only the file and page number; the true size comes from the image itself
  const pages = Array.from({ length: to - from + 1 }, (_, i) => ({ page_no: from + i, ...PAGE_DEFAULT }));
  return (
    <dialog ref={ref} onClose={onClose} onClick={closeOnBackdrop(onClose)} aria-labelledby="pages-h"
      className="m-auto h-[min(56rem,calc(100dvh-2rem))] w-[min(52rem,calc(100vw-2rem))] max-w-none rounded-xl border border-rule bg-sheet p-0 text-ink shadow-lg">
      <div className="flex h-full flex-col">
        <div className="flex h-12 shrink-0 items-center gap-3 border-b border-rule px-4">
          <h2 id="pages-h" className="min-w-0 flex-1 truncate text-base font-medium">{title}</h2>
          <Button size="sm" variant="ghost" aria-label="Close pages" onClick={onClose} className="w-7 px-0"><X aria-hidden strokeWidth={1.5} /></Button>
        </div>
        <div className="min-h-0 flex-1">
          <PageViewer fileId={fileId} pages={pages} pageNo={pageNo} onPageChange={setPageNo} evidence={[]} label={undefined} />
        </div>
      </div>
    </dialog>
  );
}
