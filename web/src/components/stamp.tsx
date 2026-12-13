import { Ban, Check, CheckCheck, CircleDashed, Clock, TriangleAlert, X, type LucideIcon } from "lucide-react";
import type { DocumentSummary, FileStatus, ReviewStatus } from "@/lib/types";
import { DOC_STATUS_LABELS, FILE_STATUS_LABELS, REVIEW_STATUS_LABELS } from "@/lib/labels";
import { cn } from "@/lib/utils";

type Tone = "quiet" | "ink" | "ledger" | "caution" | "alert";

const TONE: Record<Tone, string> = {
  quiet: "text-ink-3 border-rule-strong",
  ink: "text-ink border-ink/70",
  ledger: "text-ledger border-ledger",
  caution: "text-caution border-caution bg-caution-soft",
  alert: "text-alert border-alert bg-alert-soft",
};

/** The status mark: a small ruled stamp. Always a word and an icon, never colour alone. */
export function Stamp({ tone, icon: Icon, children }: { tone: Tone; icon: LucideIcon; children: React.ReactNode }) {
  return (
    <span className={cn("inline-flex h-5 items-center gap-1 whitespace-nowrap rounded-[3px] border px-1.5 text-xs font-medium", TONE[tone])}>
      <Icon aria-hidden size={12} strokeWidth={2} />
      {children}
    </span>
  );
}

const FILE: Record<FileStatus, [Tone, LucideIcon]> = {
  uploaded: ["quiet", Clock],
  processing: ["quiet", CircleDashed], // green is for approved and good, never for "still working"
  completed: ["ink", Check],
  completed_with_errors: ["caution", TriangleAlert],
  failed: ["alert", X],
  rejected: ["alert", Ban],
};

export function FileStatusStamp({ status }: { status: FileStatus }) {
  const [tone, icon] = FILE[status];
  return <Stamp tone={tone} icon={icon}>{FILE_STATUS_LABELS[status]}</Stamp>;
}

const DOC: Record<DocumentSummary["status"], [Tone, LucideIcon]> = {
  pending: ["quiet", Clock],
  processing: ["quiet", CircleDashed], // green is for approved and good, never for "still working"
  completed: ["ink", Check],
  failed: ["alert", X],
};

export function DocStatusStamp({ status }: { status: DocumentSummary["status"] }) {
  const [tone, icon] = DOC[status];
  return <Stamp tone={tone} icon={icon}>{DOC_STATUS_LABELS[status]}</Stamp>;
}

const REVIEW: Record<ReviewStatus, [Tone, LucideIcon]> = {
  auto_approved: ["ink", Check],
  needs_review: ["caution", TriangleAlert],
  approved: ["ledger", CheckCheck],
  rejected: ["alert", Ban],
};

export function ReviewStatusStamp({ status }: { status: ReviewStatus }) {
  const [tone, icon] = REVIEW[status];
  return <Stamp tone={tone} icon={icon}>{REVIEW_STATUS_LABELS[status]}</Stamp>;
}
