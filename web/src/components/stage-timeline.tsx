import { Check, ChevronRight, CircleDashed, Minus, X } from "lucide-react";
import type { DocumentSummary, FileKind, StageName, StageRun } from "@/lib/types";
import { errorMessage } from "@/lib/errors";
import { stageLabel } from "@/lib/labels";
import { cn, fmtDuration, fmtTime } from "@/lib/utils";

/** The six stages a person follows; the others are document sub-steps shown in the run log only. */
const MAIN: StageName[] = ["inspect", "acquire", "segment", "extract", "validate", "index"];

type State = "done" | "running" | "failed" | "todo" | "skipped";

interface Summary { state: State; ms: number; attempts: number; fromRun: number | null; docs: number }

function summarise(stage: StageName, runs: StageRun[], runNo: number): Summary {
  const mine = runs.filter((r) => r.stage === stage);
  const latest = latestPerScope(mine);
  const state: State = latest.some((r) => r.status === "running") ? "running"
    : latest.length === 0 ? "todo"
    : latest.some((r) => r.status === "failed") ? "failed" : "done";
  const newest = Math.max(0, ...latest.map((r) => r.run_no));
  return {
    state,
    ms: mine.reduce((s, r) => s + (r.duration_ms ?? 0), 0),
    attempts: Math.max(0, ...latest.map((r) => r.attempt)),
    // a reprocess re-runs only what failed, so earlier stages keep their result from an older run
    fromRun: latest.length > 0 && newest < runNo ? newest : null,
    docs: new Set(mine.map((r) => r.document_id).filter(Boolean)).size,
  };
}

/** Newest attempt per scope (whole file or one document): highest run, then latest start. */
function latestPerScope(runs: StageRun[]): StageRun[] {
  const m = new Map<string, StageRun>();
  for (const r of runs) {
    const k = r.document_id ?? "file";
    const prev = m.get(k);
    if (!prev || r.run_no > prev.run_no || (r.run_no === prev.run_no && r.started_at >= prev.started_at)) m.set(k, r);
  }
  return [...m.values()];
}

const MARK: Record<State, { icon: typeof Check; text: string; cls: string }> = {
  done: { icon: Check, text: "Done", cls: "text-ink" },
  running: { icon: CircleDashed, text: "Running", cls: "text-ledger" },
  failed: { icon: X, text: "Failed", cls: "text-alert" },
  todo: { icon: Minus, text: "Not started", cls: "text-ink-3" },
  skipped: { icon: Minus, text: "Not needed", cls: "text-ink-3" },
};

interface Props {
  stages: StageRun[];
  documents: DocumentSummary[];
  /** The file's current run; stages last run earlier say which run they come from. */
  runNo?: number;
  kind?: FileKind | null;
}

const SHEETS: (FileKind | null | undefined)[] = ["xlsx", "xls", "csv"];

export function StageTimeline({ stages, documents, runNo = 1, kind }: Props) {
  const docNo = new Map(documents.map((d, i) => [d.id, i + 1]));
  const runs = [...stages].sort((a, b) => a.started_at.localeCompare(b.started_at));
  // runs of documents replaced by a page-range fix stay in the log but no longer decide a stage's state
  const live = runs.filter((r) => r.document_id === null || docNo.has(r.document_id));
  const retries = runs.filter((r) => r.attempt > 1).length;
  return (
    <div className="flex flex-col gap-6">
      <ol aria-label="Stages" className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-rule bg-rule sm:grid-cols-3 xl:grid-cols-6">
        {MAIN.map((s, i) => {
          const raw = summarise(s, live, runNo);
          // spreadsheets map rows to invoices directly; there is no page stream to split
          const sum: Summary = s === "segment" && raw.state === "todo" && SHEETS.includes(kind) ? { ...raw, state: "skipped" } : raw;
          const m = MARK[sum.state];
          return (
            <li key={s} className={cn("flex flex-col gap-1 bg-sheet px-3 py-3", sum.state === "running" && "bg-ledger-soft", sum.state === "failed" && "bg-alert-soft")}>
              <span className="text-xs text-ink-3">Stage {i + 1}</span>
              <span className="font-medium text-ink">{stageLabel(s)}</span>
              <span className={cn("flex items-center gap-1 text-meta", m.cls)}>
                <m.icon aria-hidden size={14} strokeWidth={1.75} />
                {m.text}
                {(sum.state === "done" || sum.state === "failed") && <span className="ml-auto whitespace-nowrap text-ink-2">{fmtDuration(sum.ms)}</span>}
              </span>
              {sum.docs > 1 && (sum.state === "done" || sum.state === "failed") && <span className="text-right text-xs text-ink-3">total across {sum.docs} documents</span>}
              {sum.fromRun !== null && <span className="text-xs text-ink-3">from run {sum.fromRun}</span>}
              {sum.attempts > 1 && <span className="text-xs text-caution">{sum.attempts} attempts</span>}
            </li>
          );
        })}
      </ol>

      <details className="group overflow-x-auto rounded-lg border border-rule bg-sheet">
        <summary className="flex h-9 cursor-pointer items-center gap-2 px-3 text-meta font-medium text-ink marker:content-none focus-visible:outline-2 focus-visible:outline-ledger">
          <ChevronRight aria-hidden size={14} strokeWidth={1.75} className="text-ink-3 transition-transform group-open:rotate-90" />
          Run log
          <span className="font-normal text-ink-3">{runs.length} {runs.length === 1 ? "attempt" : "attempts"} across all stages{retries > 0 && `, ${retries} retried`}</span>
        </summary>
        <table className="ledger w-full border-collapse border-t border-rule text-left text-meta">
          <thead className="whitespace-nowrap text-ink-3">
            <tr>
              <th scope="col" className="h-8 px-3 text-right font-medium">Run</th>
              <th scope="col" className="px-3 font-medium">Stage</th>
              <th scope="col" className="px-3 font-medium">Applies to</th>
              <th scope="col" className="px-3 text-right font-medium">Attempt</th>
              <th scope="col" className="px-3 font-medium">Started</th>
              <th scope="col" className="px-3 text-right font-medium">Duration</th>
              <th scope="col" className="px-3 font-medium">Result</th>
            </tr>
          </thead>
          <tbody>
            {runs.length === 0 && (
              <tr><td colSpan={7} className="px-3 py-4 text-ink-3">No stage has started yet.</td></tr>
            )}
            {runs.map((r, i) => {
              const m = MARK[r.status === "succeeded" ? "done" : r.status];
              return (
                <tr key={i}>
                  <td className="whitespace-nowrap px-3 py-1 text-right text-ink-3">{r.run_no}</td>
                  <td className="whitespace-nowrap px-3 py-1 text-ink">{stageLabel(r.stage)}</td>
                  <td className="whitespace-nowrap px-3 py-1 text-ink-2">{r.document_id ? (docNo.has(r.document_id) ? `Document ${docNo.get(r.document_id)}` : "Replaced document") : "Whole file"}</td>
                  <td className={cn("whitespace-nowrap px-3 py-1 text-right", r.attempt > 1 ? "text-caution" : "text-ink-2")}>{r.attempt}</td>
                  <td className="whitespace-nowrap px-3 py-1 text-ink-2">{fmtTime(r.started_at)}</td>
                  <td className="whitespace-nowrap px-3 py-1 text-right text-ink-2">{fmtDuration(r.duration_ms)}</td>
                  <td className={cn("w-full px-3 py-1", m.cls)}>
                    <span className="inline-flex items-center gap-1"><m.icon aria-hidden size={14} strokeWidth={1.75} />{m.text}</span>
                    {r.error_code && <span className="ml-2 text-ink-2">{errorMessage(r.error_code)}</span>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </details>
    </div>
  );
}
