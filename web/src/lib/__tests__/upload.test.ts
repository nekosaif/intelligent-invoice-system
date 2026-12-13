import { MAX_FILE_BYTES, MAX_FILES_PER_REQUEST, perFileProgress, planUpload } from "@/lib/upload";

const f = (name: string, size = 10) => new File(["x".repeat(size)], name);

test("unsupported extensions are rejected with a reason, the rest pass", () => {
  const plan = planUpload([f("a.PDF"), f("b.docx"), f("c.xlsx"), f("noext"), f("d.jpeg"), f("e.xlsm")]);
  expect(plan.batches.flat().map((x) => x.name)).toEqual(["a.PDF", "c.xlsx", "d.jpeg"]);
  expect(plan.rejected.map((r) => [r.file.name, r.code])).toEqual([
    ["b.docx", "unsupported_type"], ["noext", "unsupported_type"], ["e.xlsm", "unsupported_type"],
  ]);
});

test("selections over 50 files are split into batches of at most 50", () => {
  const files = Array.from({ length: 121 }, (_, i) => f(`${i}.pdf`));
  const plan = planUpload(files);
  expect(MAX_FILES_PER_REQUEST).toBe(50);
  expect(plan.batches.map((b) => b.length)).toEqual([50, 50, 21]);
  expect(plan.batches.flat()).toEqual(files);
});

test("request progress is spread across files in send order", () => {
  // three files of 100, 300, 100 bytes; total includes 50 bytes of multipart overhead
  expect(perFileProgress([100, 300, 100], 0, 550)).toEqual([0, 0, 0]);
  expect(perFileProgress([100, 300, 100], 250, 550)).toEqual([1, 0.5, 0]);
  expect(perFileProgress([100, 300, 100], 550, 550)).toEqual([1, 1, 1]);
});

test("files over the 500 MB limit are rejected before sending", () => {
  const big = f("huge.pdf");
  Object.defineProperty(big, "size", { value: MAX_FILE_BYTES + 1 });
  const edge = f("edge.pdf");
  Object.defineProperty(edge, "size", { value: MAX_FILE_BYTES });
  const plan = planUpload([big, edge]);
  expect(plan.rejected.map((r) => [r.file.name, r.code])).toEqual([["huge.pdf", "too_large"]]);
  expect(plan.batches.flat().map((x) => x.name)).toEqual(["edge.pdf"]);
});
