import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { AppShell } from "@/components/app-shell";
import { ReviewScreen } from "@/components/review-screen";
import { confirmLeave } from "@/lib/unsaved";
import { INVOICE_KESTREL } from "@/mocks/invoices";

vi.mock("next/navigation", () => ({ usePathname: () => "/invoices/inv-nw-4", useRouter: () => ({ push: vi.fn() }) }));

function serve() {
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const path = url.replace(/^\/api\/v1/, "");
    const body = path === "/auth/me" ? { id: "u", email: "r@x.example", role: "reviewer" } : path === "/invoices/inv-nw-4" ? INVOICE_KESTREL : { code: "not_found" };
    return new Response(JSON.stringify(body), { status: "code" in body ? 404 : 200, headers: { "content-type": "application/json" } });
  }));
}
const ui = () => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <AppShell><ReviewScreen id="inv-nw-4" /></AppShell>
  </QueryClientProvider>,
);
async function draft() {
  const total = await screen.findByLabelText("Total");
  await userEvent.clear(total); await userEvent.type(total, "2587.68");
  return total;
}
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

test("the nav links ask before leaving unsaved review edits, and stay when told to", async () => {
  serve();
  ui();
  const total = await draft();
  const confirm = vi.fn(() => false);
  vi.stubGlobal("confirm", confirm);
  const click = new MouseEvent("click", { bubbles: true, cancelable: true });
  screen.getByRole("link", { name: "Search" }).dispatchEvent(click);
  expect(confirm).toHaveBeenCalledWith(expect.stringMatching(/unsaved/i));
  expect(click.defaultPrevented).toBe(true);
  expect(total).toHaveValue("2587.68");
  await userEvent.click(screen.getByRole("link", { name: "Reconcile" }));
  expect(confirm).toHaveBeenCalledTimes(2);
});

test("a ctrl-click opens another tab: it asks nothing and leaves the guard in place", async () => {
  serve();
  ui();
  await draft();
  const confirm = vi.fn(() => true);
  vi.stubGlobal("confirm", confirm);
  screen.getByRole("link", { name: "Search" }).dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, ctrlKey: true }));
  expect(confirm).not.toHaveBeenCalled();
  expect(confirmLeave()).toBe(true); // still guarded: this plain leave asks
  expect(confirm).toHaveBeenCalledTimes(1);
});

/** A history move away from the review screen: the URL changes first, then popstate fires. */
function move(to: string) {
  window.history.pushState(null, "", to);
  window.dispatchEvent(new PopStateEvent("popstate"));
}
afterEach(() => window.history.replaceState(null, "", "/"));

test("browser back with unsaved edits asks first; the router never sees a refused back", async () => {
  serve();
  ui();
  const total = await draft();
  const router = vi.fn(); // stands in for Next's popstate listener, which the app adds after ours
  window.addEventListener("popstate", router);
  const go = vi.spyOn(window.history, "go").mockImplementation(() => undefined);
  const confirm = vi.fn(() => false);
  vi.stubGlobal("confirm", confirm);

  move("/search");
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(router).not.toHaveBeenCalled();
  expect(go).toHaveBeenCalledWith(1); // no Navigation API in jsdom: assume Back, step forward again
  window.dispatchEvent(new PopStateEvent("popstate")); // the echo of go(1) is swallowed too, without asking again
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(router).not.toHaveBeenCalled();
  expect(total).toHaveValue("2587.68");

  confirm.mockReturnValue(true);
  move("/search");
  expect(router).toHaveBeenCalledTimes(1);
  window.removeEventListener("popstate", router);
});

test("a refused Forward goes back to the review entry, using the Navigation API's index", async () => {
  const navigation = { currentEntry: { index: 3 } };
  vi.stubGlobal("navigation", navigation);
  serve();
  ui();
  await draft();
  const go = vi.spyOn(window.history, "go").mockImplementation(() => undefined);
  vi.stubGlobal("confirm", vi.fn(() => false));
  navigation.currentEntry.index = 4; // Forward
  move("/files");
  expect(go).toHaveBeenCalledWith(-1);
  window.dispatchEvent(new PopStateEvent("popstate")); // echo
  navigation.currentEntry.index = 1; // a jump two entries back from the history menu
  move("/files");
  expect(go).toHaveBeenLastCalledWith(2);
  window.dispatchEvent(new PopStateEvent("popstate")); // its echo, so the next test starts clean
});

test("an accepted move that keeps the screen up leaves the guard on", async () => {
  serve();
  ui();
  await draft();
  const confirm = vi.fn(() => true);
  vi.stubGlobal("confirm", confirm);
  move("/search"); // accepted, but nothing unmounted the review screen
  expect(confirm).toHaveBeenCalledTimes(1);
  vi.stubGlobal("confirm", vi.fn(() => false));
  expect(confirmLeave()).toBe(false); // still asks
  const ev = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(ev);
  expect(ev.defaultPrevented).toBe(true);
});

test("a hash-only move (the skip link, then Back) is not leaving and asks nothing", async () => {
  serve();
  ui();
  await draft();
  const confirm = vi.fn(() => false);
  vi.stubGlobal("confirm", confirm);
  const router = vi.fn();
  window.addEventListener("popstate", router);
  move("/#main");
  move("/");
  expect(confirm).not.toHaveBeenCalled();
  expect(router).toHaveBeenCalledTimes(2); // the router handles it as usual
  window.removeEventListener("popstate", router);
  move("/search"); // a real move away still asks
  expect(confirm).toHaveBeenCalledTimes(1);
});

test("Sign out asks first; refused it stays signed in, accepted it signs out without a second prompt", async () => {
  serve();
  ui();
  await draft();
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, pathname: "/", search: "", assign });
  const confirm = vi.fn(() => false);
  vi.stubGlobal("confirm", confirm);
  const logouts = () => vi.mocked(fetch).mock.calls.filter(([u]) => String(u).endsWith("/auth/logout")).length;

  await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(logouts()).toBe(0);
  expect(assign).not.toHaveBeenCalled();

  confirm.mockReturnValue(true);
  await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
  await vi.waitFor(() => expect(assign).toHaveBeenCalledWith("/login"));
  expect(logouts()).toBe(1);
  const ev = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(ev);
  expect(ev.defaultPrevented).toBe(false); // the person already agreed
});

test("with no drafts, or once the review screen is gone, leaving asks nothing", async () => {
  serve();
  const confirm = vi.fn(() => false);
  vi.stubGlobal("confirm", confirm);
  const { unmount } = ui();
  await screen.findByLabelText("Total");
  expect(confirmLeave()).toBe(true);
  await draft();
  unmount();
  expect(confirmLeave()).toBe(true);
  expect(confirm).not.toHaveBeenCalled();
});

// --- the session gate and the open demo -------------------------------------------------------

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

test("until the session is known nothing of the app renders or loads: no nav, no page, no page requests", async () => {
  let answerMe!: (r: Response) => void;
  const fetch = vi.fn((url: string) => url.endsWith("/auth/me") ? new Promise<Response>((r) => { answerMe = r; }) : Promise.resolve(json({ code: "not_found" }, 404)));
  vi.stubGlobal("fetch", fetch);
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, pathname: "/invoices/inv-nw-4", search: "", assign });
  ui();
  await vi.waitFor(() => expect(fetch).toHaveBeenCalled());
  expect(screen.queryByRole("navigation", { name: "Main" })).toBeNull();
  expect(screen.queryByRole("main")).toBeNull();
  expect(fetch.mock.calls.map(([u]) => u)).toEqual(["/api/v1/auth/me"]); // the page's own queries wait
  answerMe(json({ code: "unauthorized" }, 401));
  await vi.waitFor(() => expect(assign).toHaveBeenCalledWith("/login?next=%2Finvoices%2Finv-nw-4"));
  expect(screen.queryByRole("navigation", { name: "Main" })).toBeNull();
  expect(fetch.mock.calls.map(([u]) => u)).toEqual(["/api/v1/auth/me"]);
});

function serveDemo(role: "viewer" | "reviewer", demo: boolean) {
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const path = url.replace(/^\/api\/v1/, "");
    if (path === "/auth/me") return json({ id: "u", email: "v@x.example", role });
    if (path === "/auth/demo") return demo ? new Response(null, { status: 204 }) : json({ code: "not_found" }, 404);
    return path === "/invoices/inv-nw-4" ? json(INVOICE_KESTREL) : json({ code: "not_found" }, 404);
  }));
}

test("the open demo's viewer sees a read-only note with a way to the real sign-in form", async () => {
  serveDemo("viewer", true);
  ui();
  expect(await screen.findByText(/Read-only demo/)).toBeVisible();
  expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login");
});

test.each([["viewer", false], ["reviewer", true]] as const)("no demo note for a %s when the demo is %s", async (role, demo) => {
  serveDemo(role, demo);
  ui();
  await screen.findByRole("navigation", { name: "Main" });
  await vi.waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([u]) => String(u).endsWith("/invoices/inv-nw-4"))).toBe(true));
  expect(screen.queryByText(/Read-only demo/)).toBeNull();
});
