import { fmtMoney, lineCheck, sumAmounts, isDecimal } from "@/lib/money";

test("quantity × unit price against amount, exact decimals", () => {
  expect(lineCheck("1", "420.00", "240.00")).toEqual({ expected: "420.00" });
  expect(lineCheck("12", "21.40", "256.80")).toBeNull();
  expect(lineCheck("3", "0.1", "0.30")).toBeNull(); // 0.1 * 3 is 0.30000000000000004 in floats
  expect(lineCheck("2.5", "3.333", "8.35")).toBeNull(); // 8.3325, inside the 0.02 tolerance
  expect(lineCheck("2.5", "3.333", "8.36")).toEqual({ expected: "8.33" }); // 0.0275 out
  expect(lineCheck("1", "-240.00", "-240.00")).toBeNull();
});

test("no check without all three numbers", () => {
  expect(lineCheck(null, "1.00", "1.00")).toBeNull();
  expect(lineCheck("1", "abc", "1.00")).toBeNull();
});

test("sums stay exact", () => {
  expect(sumAmounts(["0.10", "0.20", null, "-0.05"])).toBe("0.25");
  expect(sumAmounts(["256.80", "359.80", "85.50", "55.80", "49.00", "55.00", "92.00", "12.50"])).toBe("966.40");
  expect(sumAmounts([null])).toBeNull();
});

test("decimal strings", () => {
  expect(["1234.50", "-3", "0.125"].every(isDecimal)).toBe(true);
  expect(["1,234.50", "1e3", "", " 1", "1."].some(isDecimal)).toBe(false);
});

test("money is shown with the API's own decimals, at least two, and never rounded (R46)", () => {
  expect(fmtMoney("1234.5")).toBe("1,234.50");
  expect(fmtMoney("500")).toBe("500.00");
  expect(fmtMoney("0.004210")).toBe("0.004210");
  expect(fmtMoney("12.345")).toBe("12.345");
  expect(fmtMoney("-300.00")).toBe("-300.00");
  expect(fmtMoney("123456789012345678.99")).toBe("123,456,789,012,345,678.99");
  expect(fmtMoney("n/a")).toBe("n/a");
  expect(fmtMoney(null)).toBe("");
});

test("differences are exact and signed", async () => {
  const { diffAmounts } = await import("@/lib/money");
  expect(diffAmounts("1159.68", "1195.68")).toBe("+36.00");
  expect(diffAmounts("2156.40", "2155.90")).toBe("-0.50");
  expect(diffAmounts("0.1", "0.3")).toBe("+0.20");
  expect(diffAmounts("10", "10.00")).toBe("0.00");
  expect(diffAmounts(null, "1")).toBeNull();
});
