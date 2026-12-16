import { render, screen } from "@testing-library/react";
import LoginPage from "@/app/login/page";

// The open demo (DEMO_VIEWER_EMAIL): a visitor sent here from a page (?next) enters as the demo viewer without a
// click; someone who opened the sign-in form on purpose (no ?next) gets the form.
const assign = vi.fn();
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
function at(search: string, demo: Response) {
  vi.stubGlobal("location", { ...window.location, pathname: "/login", search, assign });
  const fetch = vi.fn().mockResolvedValue(demo);
  vi.stubGlobal("fetch", fetch);
  return fetch;
}
const demoCalls = (fetch: ReturnType<typeof vi.fn>) => fetch.mock.calls.filter(([u, init]) => u === "/api/v1/auth/demo" && init.method === "POST").length;
beforeEach(() => { assign.mockReset(); sessionStorage.clear(); });
afterEach(() => vi.unstubAllGlobals());

test("sent here from a page with the demo on: signs in as the demo and goes back, the form never shows", async () => {
  const fetch = at("?next=%2Ffiles", json({ id: "u", email: "demo@x", role: "viewer" }));
  render(<LoginPage />);
  await vi.waitFor(() => expect(assign).toHaveBeenCalledWith("/files"));
  expect(demoCalls(fetch)).toBe(1);
  expect(screen.queryByLabelText("Password")).toBeNull();
});

test("demo off (404): the form", async () => {
  const fetch = at("?next=%2Ffiles", json({ code: "not_found" }, 404));
  render(<LoginPage />);
  expect(await screen.findByLabelText("Password")).toBeVisible();
  expect(demoCalls(fetch)).toBe(1);
  expect(assign).not.toHaveBeenCalled();
});

test("opened on purpose (the demo note's Sign in, or after signing out): the form, no demo", async () => {
  const fetch = at("", json({ id: "u", email: "demo@x", role: "viewer" }));
  render(<LoginPage />);
  expect(await screen.findByLabelText("Password")).toBeVisible();
  expect(demoCalls(fetch)).toBe(0);
});

test("bounced back right after entering the demo (a refused cookie): the form, not a loop", async () => {
  const fetch = at("?next=%2Ffiles", json({ id: "u", email: "demo@x", role: "viewer" }));
  const first = render(<LoginPage />);
  await vi.waitFor(() => expect(assign).toHaveBeenCalledTimes(1));
  first.unmount();
  render(<LoginPage />);
  expect(await screen.findByLabelText("Password")).toBeVisible();
  expect(demoCalls(fetch)).toBe(1);
});
