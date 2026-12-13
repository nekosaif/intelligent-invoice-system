import { render, screen } from "@testing-library/react";
import { PageViewer } from "@/components/page-viewer";

const pages = [{ page_no: 4, width: 1240, height: 1754 }, { page_no: 5, width: 1240, height: 1754 }];

test("spreadsheet evidence shows the cell reference, not a page", () => {
  render(<PageViewer fileId="f-1" pages={[]} pageNo={null} onPageChange={vi.fn()} label="Total" evidence={[{ cell: "Invoices!C7", page_no: null, bbox: null }]} />);
  expect(screen.getByText("Invoices!C7")).toBeInTheDocument();
  expect(screen.queryByRole("img")).toBeNull();
});

test("the page image comes from the page route and boxes are drawn for the shown page only", () => {
  const { container } = render(
    <PageViewer fileId="f 1" pages={pages} pageNo={5} onPageChange={vi.fn()} label="Total" renderedWidth={620}
      evidence={[{ line_id: "p5l3", page_no: 5, bbox: [100, 200, 300, 240] }, { line_id: "p4l1", page_no: 4, bbox: [0, 0, 10, 10] }]} />,
  );
  expect(screen.getByRole("img", { name: /page 2 of 2/i })).toHaveAttribute("src", "/api/v1/files/f%201/pages/5/image");
  const rects = container.querySelectorAll("svg rect[data-evidence]");
  expect(rects).toHaveLength(1);
  expect(rects[0]).toHaveAttribute("x", "50");
  expect(rects[0]).toHaveAttribute("width", "100");
});

test("page switcher stays inside the document's pages", async () => {
  const { default: userEvent } = await import("@testing-library/user-event");
  const onPage = vi.fn();
  render(<PageViewer fileId="f" pages={pages} pageNo={4} onPageChange={onPage} evidence={[]} />);
  expect(screen.getByRole("button", { name: "Previous page" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Next page" }));
  expect(onPage).toHaveBeenCalledWith(5);
});

test("a box out of view scrolls the viewer, not the window", () => {
  const scrollTo = vi.fn();
  vi.stubGlobal("scrollTo", scrollTo);
  const { container } = render(<PageViewer fileId="f" pages={pages} pageNo={4} onPageChange={vi.fn()} renderedWidth={620} evidence={[{ page_no: 4, bbox: [100, 1600, 300, 1640] }]} />);
  const scroller = container.querySelector(".overflow-auto")!;
  expect(scroller.scrollTop).toBe(812); // y 800 at half scale, plus the 12px padding; jsdom reports a 0px-high viewport
  expect(scrollTo).not.toHaveBeenCalled();
  vi.unstubAllGlobals();
});
