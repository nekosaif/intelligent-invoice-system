import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { FieldForm } from "@/components/field-form";
import { INVOICE_CREDIT, INVOICE_KESTREL, INVOICE_V3 } from "@/mocks/invoices";
import type { InvoiceDetail } from "@/lib/types";

const onFocus = vi.fn();
beforeEach(() => onFocus.mockReset());

test("focusing a field highlights its evidence and saving sends the version", async () => {
  const onSave = vi.fn();
  render(<FieldForm invoice={INVOICE_V3} onSave={onSave} onFocusField={onFocus} />);
  await userEvent.click(screen.getByLabelText("Total")); expect(onFocus).toHaveBeenCalledWith("total");
  await userEvent.clear(screen.getByLabelText("Total")); await userEvent.type(screen.getByLabelText("Total"), "115.00{Enter}");
  expect(onSave).toHaveBeenCalledWith({ fields: { total: "115.00" } }, 3);
  expect(screen.getByLabelText("Invoice number")).toHaveAccessibleDescription(/not found on the page/i);   // null field explains itself
});

test("a value set aside by grounding says why, and shows the candidate", () => {
  render(<FieldForm invoice={INVOICE_V3} onSave={vi.fn()} onFocusField={onFocus} />);
  const total = screen.getByLabelText("Total");
  expect(total).toHaveAccessibleDescription(/1284\.00/);
  expect(total).toHaveAccessibleDescription(/not in the text it pointed to/i);
});

test.each([
  ["unknown_line", /line that does not exist/i],
  ["ambiguous_symbol", /could mean more than one currency/i],
  ["invalid_value", /not a valid value/i],
  ["not_visible", /not visible on the page/i],
])("rejected reason %s becomes a sentence", (reason, text) => {
  const inv: InvoiceDetail = { ...INVOICE_V3, field_meta: { ...INVOICE_V3.field_meta, total: { ...INVOICE_V3.field_meta.total!, rejected: { value: "9.00", reason } } } };
  render(<FieldForm invoice={inv} onSave={vi.fn()} onFocusField={onFocus} />);
  expect(screen.getByLabelText("Total")).toHaveAccessibleDescription(text);
});

test("confidence is written as a word, not only a colour", () => {
  render(<FieldForm invoice={INVOICE_KESTREL} onSave={vi.fn()} onFocusField={onFocus} />);
  expect(screen.getByLabelText("Supplier")).toHaveAccessibleDescription(/low confidence/i);
  expect(screen.getByLabelText("Currency")).toHaveAccessibleDescription(/high confidence/i);
  expect(screen.getByLabelText("Supplier")).toHaveAccessibleDescription(/uncertain/i); // its issue, inline
});

test("a person's correction is marked", () => {
  render(<FieldForm invoice={INVOICE_CREDIT} onSave={vi.fn()} onFocusField={onFocus} />);
  expect(screen.getByLabelText("Supplier")).toHaveAccessibleDescription(/corrected by a person/i);
  expect(screen.getByLabelText("Total")).not.toHaveAccessibleDescription(/corrected by a person/i);
});

test("Escape reverts, clearing sends null, untouched fields are not sent", async () => {
  const onSave = vi.fn();
  render(<FieldForm invoice={INVOICE_KESTREL} onSave={onSave} onFocusField={onFocus} />);
  const supplier = screen.getByLabelText("Supplier");
  await userEvent.clear(supplier); await userEvent.type(supplier, "Wrong{Escape}");
  expect(supplier).toHaveValue("Kestrel Facilities Management");
  await userEvent.clear(screen.getByLabelText("Customer"));
  await userEvent.type(screen.getByLabelText("Tax"), "{Enter}");
  expect(onSave).toHaveBeenCalledWith({ fields: { customer_name: null } }, 2);
});

test("an amount that is not a plain decimal is not sent", async () => {
  const onSave = vi.fn();
  render(<FieldForm invoice={INVOICE_KESTREL} onSave={onSave} onFocusField={onFocus} />);
  const total = screen.getByLabelText("Total");
  await userEvent.clear(total); await userEvent.type(total, "2,587.68{Enter}");
  expect(onSave).not.toHaveBeenCalled();
  expect(total).toHaveAttribute("aria-invalid", "true");
});

test("a field a person cleared says so", () => {
  const inv: InvoiceDetail = { ...INVOICE_KESTREL, tax: null, field_meta: { ...INVOICE_KESTREL.field_meta, tax: { ...INVOICE_KESTREL.field_meta.tax!, source: "human", confidence: 1 } } };
  render(<FieldForm invoice={inv} onSave={vi.fn()} onFocusField={onFocus} />);
  expect(screen.getByLabelText("Tax")).toHaveAccessibleDescription(/cleared by a person/i);
});

test("bands use the server's review_threshold", () => {
  render(<FieldForm invoice={{ ...INVOICE_KESTREL, review_threshold: 0.5 }} onSave={vi.fn()} onFocusField={onFocus} />);
  expect(screen.getByLabelText("Supplier")).toHaveAccessibleDescription(/high confidence/i); // 0.58 ≥ 0.5
});

test("inputs are read-only while saving", () => {
  render(<FieldForm invoice={INVOICE_KESTREL} saving onSave={vi.fn()} onFocusField={onFocus} />);
  expect(screen.getByLabelText("Total")).toHaveAttribute("readonly");
});
