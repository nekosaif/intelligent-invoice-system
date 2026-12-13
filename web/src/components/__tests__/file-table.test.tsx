import { render, screen } from "@testing-library/react";
import { FileTable } from "@/components/file-table";

test("file row shows stage, progress and error reason", () => {
  render(<FileTable files={[{ id: "1", original_name: "a.pdf", status: "processing", page_count: 10, pages_done: 4, current_stage: "acquire", error_code: null },
                            { id: "2", original_name: "b.pdf", status: "rejected", page_count: null, pages_done: 0, current_stage: null, error_code: "encrypted" }]} />);
  expect(screen.getByRole("progressbar", { name: "a.pdf" })).toHaveAttribute("aria-valuenow", "40");
  expect(screen.getByText("Reading pages")).toBeInTheDocument();
  expect(screen.getByText("Password-protected PDF. Remove the password and upload again.")).toBeInTheDocument();
});

test("status is written out, not only coloured", () => {
  render(<FileTable files={[{ id: "3", original_name: "c.pdf", status: "completed_with_errors", page_count: 3, pages_done: 3, current_stage: null, error_code: null }]} />);
  expect(screen.getByText("Completed with errors")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "c.pdf" })).toHaveAttribute("href", "/files/3");
});
