import { confidenceBand, toRect } from "@/lib/bbox";

test("box scales with the rendered page", () => {
  expect(toRect([100, 200, 300, 240], { width: 1000, height: 2000 }, 500)).toEqual({ x: 50, y: 100, w: 100, h: 20 });
});

test("confidence bands", () => {
  expect([0.9, 0.7, 0.3].map((c) => confidenceBand(c, 0.85))).toEqual(["high", "medium", "low"]);
});

test("band edges are inclusive", () => {
  expect([0.85, 0.6, 0.5999].map((c) => confidenceBand(c, 0.85))).toEqual(["high", "medium", "low"]);
});
