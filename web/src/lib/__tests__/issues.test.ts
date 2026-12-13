import { issueLine, issueSentence, noteSentence, signalReasons } from "@/lib/issues";
import { fieldPathLabel } from "@/lib/labels";
import { INVOICE_KESTREL, INVOICE_V3, sig } from "@/mocks/invoices";
import type { Issue } from "@/lib/types";

const issue = (o: Partial<Issue>): Issue => ({ id: "i", code: "x", severity: "warning", field: null, message: "", details: {}, resolved_at: null, ...o });

test("the server's developer strings become sentences with the numbers in them", () => {
  const [line, totals, low, scan] = INVOICE_KESTREL.issues as [Issue, Issue, Issue, Issue];
  expect(line.message).toBe("line 4: quantity x unit price differs from amount"); // what the API sends
  expect(issueSentence(line, INVOICE_KESTREL)).toBe("Line 4: 1 × 420.00 is 420.00, but the amount reads 240.00.");
  expect(issueSentence(totals, INVOICE_KESTREL)).toBe("Subtotal plus tax is 2,587.68, but the total reads 2,867.68.");
  expect(issueSentence(low, INVOICE_KESTREL)).toBe("Supplier is uncertain (confidence 58%, review below 85%). Check it against the page.");
  expect(issueSentence(scan)).toMatch(/^The scan is poor/);
  const [missing, , ungrounded] = INVOICE_V3.issues as [Issue, Issue, Issue];
  expect(issueSentence(missing, INVOICE_V3)).toBe("Invoice number was not found. Enter it from the page.");
  expect(issueSentence(ungrounded, INVOICE_V3)).toBe("The model read the total as “1284.00”. The value read was set aside because it is not in the text it pointed to.");
});

test("an unknown code falls back to the server's message, tidied", () => {
  expect(issueSentence(issue({ code: "brand_new", message: "something odd happened" }))).toBe("Something odd happened.");
  expect(issueSentence(issue({ code: "totals_mismatch" }))).toBe("Subtotal plus tax does not equal the total.");
});

test("line paths use the stored 1-based position; older servers sent a 0-based details.position", () => {
  expect(issueLine(issue({ field: "line_items[4].amount" }))).toEqual({ position: 4, column: "amount" });
  expect(issueLine(issue({ field: "line_items[2]" }))).toEqual({ position: 2, column: null });
  expect(issueLine(issue({ field: "line_items", details: { position: 3 } }))).toEqual({ position: 4, column: null });
  expect(fieldPathLabel("line_items[4].unit_price")).toBe("Line 4 unit price");
});

test("note codes read as sentences; free text is kept", () => {
  expect(noteSentence("ambiguous_date")).toBe("The date could be read day first or month first.");
  expect(noteSentence("unparseable_invoice_date")).toBe("The spreadsheet cell could not be read as invoice date.");
  expect(noteSentence("Invoices!C7:ungrounded:not_in_evidence")).toMatch(/^Invoices!C7: The value read was set aside/);
  expect(noteSentence("pages 3-4: context overflow, split in halves")).toBe("Pages 3-4 was too long for the model in one go, so it was read in parts.");
  expect(noteSentence("some_new_note")).toBe("Some new note.");
});

test("signals explain a doubtful value, from the scorer's real feature names", () => {
  // a scan: fuzzy match, second read disagreed, low OCR confidence
  expect(signalReasons(sig({ grounded_exact: 0, grounded_fuzzy: 1, ocr_conf: 0.64, agree: 0, disagree: 1 })))
    .toEqual(["Close but not exact match to the page text", "Second read disagreed", "Reader confidence 0.64"]);
  expect(signalReasons(sig({}))).toEqual(["Exact match to the page text"]);
  // live case from the milestone review: low 55% with disagree + grounded_exact
  expect(signalReasons(sig({ disagree: 1, agree: 0 }))).toEqual(["Exact match to the page text", "Second read disagreed"]);
  // ungrounded fields carry ocr_conf 0: never "Reader confidence 0.00"
  expect(signalReasons(sig({ grounded_exact: 0, ocr_conf: 0 }))).toEqual(["Not found in the page text"]);
  expect(signalReasons(sig({ grounded_exact: 0, inferred: 1, ocr_conf: 0 }))).toEqual(["Worked out, not printed on the page"]);
  // text layer and spreadsheet values: OCR confidence does not apply
  expect(signalReasons(sig({ source_text_layer: 1, ocr_conf: 0.5 }))).toEqual(["Exact match to the page text"]);
  expect(signalReasons(sig({ arith_fail: 1, ambiguous: 1 }))).toEqual(["Exact match to the page text", "The amounts do not add up", "Date order is ambiguous"]);
});
