import { csvCell, toCsv } from "@/lib/csv";

test("cells are quoted when needed and never become formulas", () => {
  expect(csvCell("Halden Freight AS")).toBe("Halden Freight AS");
  expect(csvCell('Corvid "Print", Signage')).toBe('"Corvid ""Print"", Signage"');
  expect(csvCell("=HYPERLINK(1)")).toBe("'=HYPERLINK(1)");
  expect(csvCell("-300.00")).toBe("-300.00"); // a negative amount stays a number
  expect(csvCell("-cmd")).toBe("'-cmd");
  expect(csvCell(null)).toBe("");
  expect(toCsv(["a", "b"], [["1", 2]])).toBe("a,b\r\n1,2\r\n");
});
