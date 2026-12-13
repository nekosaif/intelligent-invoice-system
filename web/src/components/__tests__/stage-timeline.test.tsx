import { render, screen, within } from "@testing-library/react";
import type { DocumentSummary, StageRun } from "@/lib/types";
import { StageTimeline } from "@/components/stage-timeline";

const r = (stage: StageRun["stage"], status: StageRun["status"], attempt: number, at: string, document_id: string | null = null, run_no = 1): StageRun =>
  ({ stage, status, attempt, run_no, duration_ms: 1000, error_code: status === "failed" ? "llm_refused" : null, document_id, started_at: `2026-12-13T10:${at}:00Z` });
const d = (id: string): DocumentSummary => ({ id, page_from: 1, page_to: 1, status: "completed", error_code: null, invoice_id: null, uncertain_split: false });

const extractCell = () => within(screen.getByRole("list", { name: "Stages" })).getByText("Extracting").closest("li")!;

test("a later successful run clears an earlier failure even though its attempt number is lower", () => {
  render(<StageTimeline documents={[d("a")]} stages={[r("extract", "failed", 1, "00", "a"), r("extract", "failed", 2, "01", "a"), r("extract", "succeeded", 1, "05", "a")]} />);
  expect(within(extractCell()).getByText("Done")).toBeInTheDocument();
});

test("runs for documents that no longer exist do not mark the stage failed", () => {
  render(<StageTimeline documents={[d("b")]} stages={[r("extract", "failed", 2, "01", "gone"), r("extract", "succeeded", 1, "05", "b")]} />);
  expect(within(extractCell()).getByText("Done")).toBeInTheDocument();
});

test("a failed latest attempt shows Failed with the attempt count", () => {
  render(<StageTimeline documents={[d("a")]} stages={[r("extract", "failed", 1, "00", "a"), r("extract", "failed", 2, "01", "a")]} />);
  expect(within(extractCell()).getByText("Failed")).toBeInTheDocument();
  expect(within(extractCell()).getByText("2 attempts")).toBeInTheDocument();
});

const cell = (name: string) => within(screen.getByRole("list", { name: "Stages" })).getByText(name).closest("li")!;

test("after reprocessing only failed documents, earlier stages still read as done, from run 1", () => {
  render(<StageTimeline runNo={2} documents={[d("a")]} stages={[
    r("inspect", "succeeded", 1, "00"), r("acquire", "succeeded", 1, "01"), r("segment", "succeeded", 1, "02"),
    r("extract", "failed", 2, "03", "a"), r("extract", "succeeded", 1, "10", "a", 2),
  ]} />);
  for (const s of ["Checking file", "Reading pages", "Finding documents", "Extracting"]) expect(within(cell(s)).getByText("Done")).toBeInTheDocument();
  expect(within(cell("Checking file")).getByText("from run 1")).toBeInTheDocument();
  expect(within(cell("Extracting")).queryByText(/from run/)).toBeNull();
});

test("spreadsheets show the split stage as not needed", () => {
  render(<StageTimeline kind="xlsx" documents={[]} stages={[r("inspect", "succeeded", 1, "00")]} />);
  expect(within(cell("Finding documents")).getByText("Not needed")).toBeInTheDocument();
});

test("a duration summed over several documents says so", () => {
  render(<StageTimeline documents={[d("a"), d("b")]} stages={[r("extract", "succeeded", 1, "00", "a"), r("extract", "succeeded", 1, "01", "b")]} />);
  expect(within(cell("Extracting")).getByText("total across 2 documents")).toBeInTheDocument();
});
