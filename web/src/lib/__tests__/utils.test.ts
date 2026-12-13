import { cn, fmtAge, fmtUsd } from "@/lib/utils";

test("cn keeps the theme's type steps next to a colour", () => {
  expect(cn("text-meta", "text-ink-2")).toBe("text-meta text-ink-2");
  expect(cn("text-sm", "text-meta")).toBe("text-meta"); // a later size still wins
  expect(cn("text-section text-alert")).toBe("text-section text-alert");
});

test("money in dollars is shown as sent", () => {
  expect(fmtUsd("0.004210")).toBe("US$0.004210");
});

test("ages read in plain words", () => {
  const now = Date.parse("2026-12-13T12:00:00Z");
  expect(fmtAge("2026-12-13T11:59:50Z", now)).toBe("just now");
  expect(fmtAge("2026-12-13T11:35:00Z", now)).toBe("25 min ago");
  expect(fmtAge("2026-12-13T09:00:00Z", now)).toBe("3 hours ago");
  expect(fmtAge("2026-12-09T12:00:00Z", now)).toBe("4 days ago");
});
