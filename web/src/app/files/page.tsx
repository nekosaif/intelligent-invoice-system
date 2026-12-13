"use client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "next/navigation";
import { useDeferredValue, useState } from "react";
import { FileTable } from "@/components/file-table";
import { Kbd } from "@/components/kbd";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { LoadFailed, Notice, SkeletonRows, ToggleGroup } from "@/components/ui/kit";
import { UploadZone } from "@/components/upload-zone";
import { api, ApiError } from "@/lib/api";
import type { FileStatus, FileSummary } from "@/lib/types";
import { errorMessage } from "@/lib/errors";
import { FILE_STATUS_LABELS } from "@/lib/labels";
import { fetchAll, roleAllows, useFiles, useMe } from "@/lib/queries";
import { useShortcutsOn } from "@/lib/shortcuts";
import { fmtInt } from "@/lib/utils";

const PAGE = 50;
// lifecycle order: what is waiting, what is working, how it ended
const FILTERS: (FileStatus | undefined)[] = [undefined, "uploaded", "processing", "completed", "completed_with_errors", "failed", "rejected"];

export default function FilesPage() {
  const sp = useSearchParams();
  // ?status=failed (from Operations, "See failed files") opens the list filtered
  const [status, setStatus] = useState<FileStatus | undefined>(() => FILTERS.find((s) => s && s === sp?.get("status")));
  const [offset, setOffset] = useState(0);
  const [name, setName] = useState("");
  const q = useDeferredValue(name.trim().toLowerCase());
  const files = useFiles({ status, limit: PAGE, offset });
  // A name filter looks through every file, not just this page (the API has no name filter yet).
  const everything = useQuery({
    queryKey: ["files", "all", status ?? ""],
    queryFn: ({ signal }) => fetchAll<FileSummary>(`/files${status ? `?status=${status}` : ""}`, signal),
    enabled: !!q,
    staleTime: 10_000,
  });
  const me = useMe();
  const keysOn = useShortcutsOn();
  const canWrite = roleAllows(me.data?.role, "reviewer");
  const qc = useQueryClient();
  const reprocess = useMutation({
    mutationFn: (id: string) => api.post(`/files/${encodeURIComponent(id)}/reprocess`, { only_failed: true }),
    onSettled: () => qc.invalidateQueries({ queryKey: ["files"] }),
  });

  const total = files.data?.total ?? 0;
  const matches = q ? (everything.data ?? []).filter((f) => f.original_name.toLowerCase().includes(q)) : null;
  const shown = matches ?? files.data?.items ?? [];
  return (
    <div className="flex flex-col gap-5">
      <title>Files – Docintel</title>
      <header className="flex items-baseline gap-3">
        <h1 className="text-xl font-medium">Files</h1>
        {files.data && <span className="text-ink-3">{fmtInt(total)} {status ? FILE_STATUS_LABELS[status].toLowerCase() : "in total"}</span>}
      </header>

      {canWrite && <UploadZone />}

      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <ToggleGroup label="Filter by status" value={status} onChange={(s) => { setStatus(s); setOffset(0); }}
          options={FILTERS.map((s) => ({ value: s, label: s ? FILE_STATUS_LABELS[s] : "All" }))} />
        <Input type="search" aria-label="Filter by file name" placeholder="Filter by name" value={name} onChange={(e) => setName(e.target.value)}
          className="h-8 w-56 text-meta [&::-webkit-search-cancel-button]:appearance-none" />
        {keysOn && <span className="ml-auto hidden text-xs text-ink-3 sm:inline"><Kbd>J</Kbd> <Kbd>K</Kbd> move between files</span>}
      </div>

      {reprocess.error && <Notice tone="alert">{errorMessage(reprocess.error instanceof ApiError ? reprocess.error.code : "network")}</Notice>}
      {files.isError && files.data && (
        <LoadFailed message={`Could not refresh: ${errorMessage(files.error instanceof ApiError ? files.error.code : "network")} Showing the last list loaded.`} onRetry={() => void files.refetch()} retrying={files.isFetching} />
      )}

      {files.isPending || (q && everything.isPending) ? <SkeletonRows label="Loading files" cols={6} />
        : !files.data ? <LoadFailed message={errorMessage(files.error instanceof ApiError ? files.error.code : "network")} onRetry={() => void files.refetch()} retrying={files.isFetching} />
        : (
          <div className="overflow-x-auto rounded-lg border border-rule bg-sheet">
            {shown.length === 0 ? (
              <p className="px-3 py-6 text-ink-2">
                {q ? `No file name contains “${name.trim()}”.` : status ? `No ${FILE_STATUS_LABELS[status].toLowerCase()} files.` : canWrite ? "No files yet. Drop a batch of invoices above to start." : "No files yet."}
              </p>
            ) : (
              <FileTable files={shown} onReprocess={canWrite ? (id) => reprocess.mutate(id) : undefined} reprocessing={reprocess.isPending ? reprocess.variables : null} />
            )}
          </div>
        )}

      {matches && <p className="text-meta text-ink-3">{fmtInt(matches.length)} {matches.length === 1 ? "file matches" : "files match"} “{name.trim()}”{status ? ` among ${FILE_STATUS_LABELS[status].toLowerCase()} files` : ""}</p>}
      {!matches && total > PAGE && (
        <nav aria-label="Pages" className="flex items-center justify-end gap-3 text-meta text-ink-2">
          <span>{fmtInt(offset + 1)}–{fmtInt(Math.min(offset + PAGE, total))} of {fmtInt(total)}</span>
          <Button size="sm" disabled={offset === 0} onClick={() => setOffset(offset - PAGE)}>Previous</Button>
          <Button size="sm" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>Next</Button>
        </nav>
      )}
    </div>
  );
}
