export type Segment = [number, number];

/** Full, ordered, non-overlapping coverage of 1..pageCount. Returns a sentence, or null when valid. Mirrors the server's 422. */
export function validateSegments(segments: Segment[], pageCount: number): string | null {
  if (segments.length === 0) return "Add at least one page range.";
  for (const [i, [from, to]] of segments.entries()) {
    if (from > to) return `Range ${from}–${to} runs backwards.`;
    if (from < 1 || from < (segments[i - 1]?.[0] ?? 1)) return "Ranges must be in page order, starting at page 1.";
  }
  let next = 1;
  for (const [from, to] of segments) {
    if (from < next) return `Page ${from} is in more than one range.`;
    if (from > next) return `Page ${next} is not in any range.`;
    if (to > pageCount) return `The file has ${pageCount} pages; page ${to} does not exist.`;
    next = to + 1;
  }
  return next <= pageCount ? `Page ${next} is not in any range.` : null;
}

/** "1-2, 3, 4–7" → [[1,2],[3,3],[4,7]]. Commas or semicolons separate; hyphen, en dash or em dash join. */
export function parseRanges(text: string): { segments: Segment[] } | { error: string } {
  const segments: Segment[] = [];
  for (const raw of text.split(/[,;]/)) {
    const part = raw.trim();
    if (!part) continue;
    const m = /^(\d+)\s*(?:[-–—]\s*(\d+))?$/.exec(part);
    if (!m) return { error: `“${part}” is not a page or a range like 3-5.` };
    const from = Number(m[1]);
    segments.push([from, m[2] === undefined ? from : Number(m[2])]);
  }
  return { segments };
}

export const formatRanges = (segments: Segment[]) =>
  segments.map(([a, b]) => (a === b ? `${a}` : `${a}-${b}`)).join(", ");
