import { api, ApiError } from "@/lib/api";

const assign = vi.fn();
beforeEach(() => {
  vi.stubGlobal("location", { ...window.location, pathname: "/files/9", search: "?x=1", assign });
  assign.mockReset();
});
afterEach(() => vi.unstubAllGlobals());

function mockFetch(status: number, body: unknown = {}) {
  const fn = vi.fn().mockResolvedValue(new Response(status === 204 ? null : JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));
  vi.stubGlobal("fetch", fn);
  return fn;
}

test("same-origin /api/v1, cookies included, If-Match when a version is given", async () => {
  const fetch = mockFetch(200, { ok: true });
  await api.patch("/invoices/7", { total: "1.00" }, { version: 4 });
  const [url, init] = fetch.mock.calls[0]!;
  expect(url).toBe("/api/v1/invoices/7");
  expect(init.credentials).toBe("include");
  expect(new Headers(init.headers).get("If-Match")).toBe("4");
  expect(init.body).toBe(JSON.stringify({ total: "1.00" }));
});

test("no If-Match without a version", async () => {
  const fetch = mockFetch(200, {});
  await api.get("/files");
  expect(new Headers(fetch.mock.calls[0]![1].headers).has("If-Match")).toBe(false);
});

test("401 sends the user to /login and remembers where they were", async () => {
  mockFetch(401, { code: "unauthorized" });
  await expect(api.get("/files")).rejects.toBeInstanceOf(ApiError);
  expect(assign).toHaveBeenCalledWith("/login?next=%2Ffiles%2F9%3Fx%3D1");
});

test("a failed login is an error for the form, not a redirect", async () => {
  mockFetch(401, { code: "invalid_credentials" });
  await expect(api.post("/auth/login", { email: "a@b.c", password: "x" })).rejects.toMatchObject({ status: 401 });
  expect(assign).not.toHaveBeenCalled();
});

test("error body code is kept", async () => {
  mockFetch(409, { code: "busy" });
  await expect(api.post("/files/1/reprocess", {})).rejects.toMatchObject({ status: 409, code: "busy" });
});

test("a session 401 without a body code is unauthorized, a login 401 is invalid_credentials", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("", { status: 401 })));
  await expect(api.get("/files")).rejects.toMatchObject({ code: "unauthorized" });
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("", { status: 401 })));
  await expect(api.post("/auth/login", {})).rejects.toMatchObject({ code: "invalid_credentials" });
});

test("ids are encoded into API paths by callers; the client leaves paths alone", async () => {
  const fetch = mockFetch(200, {});
  await api.get(`/files/${encodeURIComponent("a/../b")}`);
  expect(fetch.mock.calls[0]![0]).toBe("/api/v1/files/a%2F..%2Fb");
});
