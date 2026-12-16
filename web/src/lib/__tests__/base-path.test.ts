// The app served under a sub-path (NEXT_PUBLIC_BASE_PATH, inlined at build time). Next prefixes
// Link, router.push and redirect() itself; these are the raw URLs the app builds by hand.
const BASE = "/sub";
const assign = vi.fn();

async function load() {
  vi.resetModules();
  vi.stubEnv("NEXT_PUBLIC_BASE_PATH", BASE);
  return { api: await import("@/lib/api"), redirect: await import("@/lib/redirect"), upload: await import("@/lib/upload") };
}

beforeEach(() => {
  vi.stubGlobal("location", { ...window.location, pathname: `${BASE}/files/9`, search: "?x=1", assign });
  assign.mockReset();
});
afterEach(() => { vi.unstubAllGlobals(); vi.unstubAllEnvs(); });

test("API calls and page images go under the base path", async () => {
  const { api } = await load();
  const fetch = vi.fn().mockResolvedValue(new Response("{}", { status: 200 }));
  vi.stubGlobal("fetch", fetch);
  await api.api.get("/files");
  expect(fetch.mock.calls[0]![0]).toBe("/sub/api/v1/files");
  expect(api.apiUrl("/files/1/pages/2/image")).toBe("/sub/api/v1/files/1/pages/2/image");
});

test("a 401 goes to the prefixed login page, and back to the prefixed page after", async () => {
  const { api } = await load();
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("", { status: 401 })));
  await expect(api.api.get("/files")).rejects.toMatchObject({ status: 401 });
  expect(assign).toHaveBeenCalledWith("/sub/login?next=%2Fsub%2Ffiles%2F9%3Fx%3D1");
});

test("no redirect loop on the login page itself", async () => {
  const { api } = await load();
  vi.stubGlobal("location", { ...window.location, pathname: `${BASE}/login`, search: "", assign });
  api.redirectToLogin();
  expect(assign).not.toHaveBeenCalled();
});

test.each([
  [null, "/sub/files"],
  ["/sub/files/3?x=1", "/sub/files/3?x=1"],
  ["/sub", "/sub"],
  ["/other-app/files", "/sub/files"], // same host, another app: not ours
  ["/subway", "/sub/files"],
  ["https://evil.com/sub/files", "/sub/files"],
])("safeNext(%j) stays inside the base path", async (next, expected) => {
  const { redirect } = await load();
  expect(redirect.safeNext(next, "https://h.example")).toBe(expected);
});

test("uploads post under the base path", async () => {
  const { upload } = await load();
  const open = vi.fn();
  vi.stubGlobal("XMLHttpRequest", class { upload = {}; open = open; send() {} });
  void upload.uploadBatch([new File(["x"], "a.pdf")], () => {});
  expect(open).toHaveBeenCalledWith("POST", "/sub/api/v1/files");
});
