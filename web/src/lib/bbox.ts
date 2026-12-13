/** Spec §7.4 default, used only if an InvoiceDetail arrives without review_threshold. */
export const REVIEW_THRESHOLD = 0.85;

/** Page-pixel box [x0, y0, x1, y1] of the stored PNG → box in the image as rendered `renderedWidth` px wide. */
export function toRect(bbox: [number, number, number, number], page: { width: number; height: number }, renderedWidth: number) {
  const k = renderedWidth / page.width; // the image keeps its aspect ratio, so one factor serves both axes
  const [x0, y0, x1, y1] = bbox;
  return { x: x0 * k, y: y0 * k, w: (x1 - x0) * k, h: (y1 - y0) * k };
}

export type Band = "high" | "medium" | "low";

export function confidenceBand(c: number, threshold: number): Band {
  if (c >= threshold) return "high";
  return c >= threshold - 0.25 - 1e-9 ? "medium" : "low"; // 1e-9: 0.85 − 0.25 is 0.6000000000000001 in floats
}

/** A page whose stored size is not known here (A4 at 150 DPI): only used to reserve space until the image loads. */
export const PAGE_DEFAULT = { width: 1240, height: 1754 } as const;
