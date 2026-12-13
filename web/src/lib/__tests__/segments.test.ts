import { formatRanges, parseRanges, validateSegments } from "@/lib/segments";

test.each([
  [[[1, 2], [3, 3]], 3, null],
  [[[1, 10]], 10, null],
  [[], 3, "Add at least one page range."],
  [[[1, 1], [3, 3]], 3, "Page 2 is not in any range."],
  [[[1, 2], [2, 3]], 3, "Page 2 is in more than one range."],
  [[[2, 3], [1, 1]], 3, "Ranges must be in page order, starting at page 1."],
  [[[1, 2]], 3, "Page 3 is not in any range."],
  [[[1, 4]], 3, "The file has 3 pages; page 4 does not exist."],
  [[[3, 1]], 3, "Range 3–1 runs backwards."],
  [[[0, 3]], 3, "Ranges must be in page order, starting at page 1."],
] as [[number, number][], number, string | null][])("validateSegments(%j, %i)", (segs, pages, expected) => {
  expect(validateSegments(segs, pages)).toBe(expected);
});

test("parseRanges reads what people type", () => {
  expect(parseRanges("1-2, 3, 4–7")).toEqual({ segments: [[1, 2], [3, 3], [4, 7]] });
  expect(parseRanges(" 1 - 2 ;3 ")).toEqual({ segments: [[1, 2], [3, 3]] });
  expect(parseRanges("1-2, x")).toEqual({ error: "“x” is not a page or a range like 3-5." });
  expect(parseRanges("")).toEqual({ segments: [] });
});

test("formatRanges round-trips", () => {
  expect(formatRanges([[1, 2], [3, 3], [4, 7]])).toBe("1-2, 3, 4-7");
});
