import { render, screen } from "@testing-library/react";
import { IssueList } from "@/components/issue-list";

test("the count line includes notes", () => {
  const issue = (id: string, severity: "error" | "warning" | "info") => ({ id, code: "x", severity, field: null, message: id, details: {}, resolved_at: null });
  render(<IssueList issues={[issue("a", "error"), issue("b", "info"), issue("c", "info")]} onSelect={vi.fn()} />);
  expect(screen.getByText("1 error, 2 notes")).toBeInTheDocument();
});
