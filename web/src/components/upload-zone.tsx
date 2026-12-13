"use client";
import { useQueryClient } from "@tanstack/react-query";
import { FileUp } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { ApiError } from "@/lib/api";
import type { FileSummary } from "@/lib/types";
import { errorMessage } from "@/lib/errors";
import { ACCEPT_ATTR, planUpload, uploadBatch } from "@/lib/upload";
import { shortcutAllowed, useShortcutsOn } from "@/lib/shortcuts";
import { cn, fmtBytes } from "@/lib/utils";
import { Kbd } from "./kbd";
import { Button } from "./ui/button";

interface Item {
  key: string;
  name: string;
  size: number;
  progress: number;
  state: "waiting" | "sending" | "sent" | "error";
  code?: string;
  result?: FileSummary;
}

let seq = 0;

export function UploadZone() {
  const input = useRef<HTMLInputElement>(null);
  const [items, setItems] = useState<Item[]>([]);
  const [over, setOver] = useState(false);
  const qc = useQueryClient();
  const keysOn = useShortcutsOn();

  // "u" opens the picker from anywhere on the page.
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key.toLowerCase() !== "u" || !shortcutAllowed(e)) return;
      e.preventDefault();
      input.current?.click();
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  const patch = (keys: string[], fn: (it: Item, i: number) => Partial<Item>) =>
    setItems((all) => all.map((it) => { const i = keys.indexOf(it.key); return i === -1 ? it : { ...it, ...fn(it, i) }; }));

  async function start(files: File[]) {
    if (!files.length) return;
    const plan = planUpload(files);
    const mk = (f: File, extra: Partial<Item>): Item => ({ key: `u${seq++}`, name: f.name, size: f.size, progress: 0, state: "waiting", ...extra });
    const batches = plan.batches.map((b) => b.map((f) => mk(f, {})));
    const rejected = plan.rejected.map((r) => mk(r.file, { state: "error", code: r.code }));
    setItems((all) => [...rejected, ...batches.flat(), ...all]);

    // Batches go one after another: the server caps a request at 50 files.
    for (const [bi, batch] of plan.batches.entries()) {
      const keys = batches[bi]!.map((it) => it.key);
      patch(keys, () => ({ state: "sending" }));
      try {
        const res = await uploadBatch(batch, (p) => patch(keys, (_, i) => ({ progress: p[i] ?? 0 })));
        // the server sniffs content and may reject a part even though the request succeeded
        patch(keys, (_, i) => {
          const r = res[i];
          return r && (r.status === "rejected" || r.status === "failed")
            ? { state: "error", progress: 1, result: r, code: r.error_code ?? "unsupported_type" }
            : { state: "sent", progress: 1, result: r };
        });
      } catch (e) {
        const code = e instanceof ApiError ? e.code : "network";
        patch(keys, () => ({ state: "error", code }));
        if (e instanceof ApiError && e.status === 401) {
          // session ended: the page is going to /login, so do not send the remaining batches
          patch(batches.slice(bi + 1).flat().map((it) => it.key), () => ({ state: "error", code: "unauthorized" }));
          return;
        }
      }
      await qc.invalidateQueries({ queryKey: ["files"] }); // restarts polling, which stops once nothing is in flight
    }
  }

  const busy = items.some((it) => it.state === "sending" || it.state === "waiting");

  return (
    <section aria-label="Upload files" className="flex flex-col gap-2">
      <div
        onDragOver={(e) => { e.preventDefault(); setOver(true); }}
        onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOver(false); }}
        onDrop={(e) => { e.preventDefault(); setOver(false); void start(Array.from(e.dataTransfer.files)); }}
        className={cn(
          "flex min-h-16 flex-wrap items-center gap-x-4 gap-y-3 rounded-lg border border-dashed px-4 py-3 transition-colors",
          over ? "border-ledger bg-ledger-soft" : "border-rule-strong bg-sheet",
        )}
      >
        <FileUp aria-hidden size={20} strokeWidth={1.5} className="shrink-0 text-ink-3" />
        <div className="min-w-0 flex-1 basis-40">
          <p className="text-ink">{over ? "Release to upload" : "Drop invoices here"}</p>
          <p className="hidden text-meta text-ink-3 sm:block">PDF, scans and photos, XLSX, XLS or CSV, up to 500 MB each. Large selections go up 50 files at a time.</p>
        </div>
        {keysOn && <span className="hidden text-xs text-ink-3 sm:inline">Press <Kbd>U</Kbd></span>}
        <Button variant="primary" onClick={() => input.current?.click()}>Choose files</Button>
        <input
          ref={input}
          type="file"
          multiple
          accept={ACCEPT_ATTR}
          className="sr-only"
          tabIndex={-1}
          aria-label="Choose files to upload"
          onChange={(e) => { void start(Array.from(e.target.files ?? [])); e.target.value = ""; }}
        />
      </div>

      {items.length > 0 && (
        <div className="rounded-lg border border-rule bg-sheet">
          <div className="flex h-9 items-center justify-between border-b border-rule px-3 text-meta">
            <span className="text-ink-2" aria-live="polite">
              {busy ? `Uploading ${items.filter((i) => i.state !== "sent" && i.state !== "error").length} of ${items.length}` : `${items.filter((i) => i.state === "sent").length} accepted, ${items.filter((i) => i.state === "error").length} not accepted`}
            </span>
            {!busy && <Button variant="ghost" size="sm" onClick={() => setItems([])}>Clear list</Button>}
          </div>
          <ul className="max-h-60 divide-y divide-rule overflow-auto">
            {items.map((it) => (
              <li key={it.key} className="grid grid-cols-[minmax(0,1fr)_4rem_6rem] items-center gap-3 px-3 py-2 text-meta sm:grid-cols-[minmax(0,1fr)_5rem_10rem]">
                <span className="truncate text-ink" title={it.name}>{it.name}</span>
                <span className="text-right text-xs text-ink-3">{fmtBytes(it.size)}</span>
                <UploadState item={it} />
                {it.state === "error" && it.code && <p className="col-span-3 text-alert">{errorMessage(it.code)}</p>}
                {it.result?.duplicate_of && (
                  <p className="col-span-3 text-ink-2">
                    Already uploaded. <Link className="underline underline-offset-2" href={`/files/${encodeURIComponent(it.result.duplicate_of)}`}>Open the earlier copy</Link>
                  </p>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

function UploadState({ item }: { item: Item }) {
  if (item.state === "sending") {
    const pct = Math.round(item.progress * 100);
    return <progress className="bar" aria-label={`Uploading ${item.name}`} max={100} value={pct} aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} />;
  }
  const text = item.result?.status === "rejected" ? "Rejected" : { waiting: "Waiting", sent: "Accepted", error: "Not sent" }[item.state];
  return <span className={cn("text-right", item.state === "error" ? "text-alert" : "text-ink-3")}>{text}</span>;
}
