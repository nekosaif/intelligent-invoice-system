// @vitest-environment node
import { NextRequest } from "next/server";
import { proxy } from "@/proxy";

// a signed-in browser: without the session cookie a page is redirected to sign-in (test below)
const page = () => new NextRequest("http://localhost/files", { headers: { cookie: "__Host-session=t" } });
afterEach(() => vi.unstubAllEnvs());

test("in production every page response carries the contracts §6 CSP with a fresh script nonce", () => {
  vi.stubEnv("NODE_ENV", "production");
  const a = proxy(page()).headers.get("Content-Security-Policy")!;
  const b = proxy(page()).headers.get("Content-Security-Policy")!;
  const nonce = (csp: string) => /'nonce-([A-Za-z0-9+/=]+)'/.exec(csp)?.[1];
  expect(nonce(a)).toBeTruthy();
  expect(nonce(a)).not.toBe(nonce(b)); // per request, never reused
  expect(a).toContain(`script-src 'self' 'nonce-${nonce(a)}' 'strict-dynamic'`);
  for (const d of ["default-src 'self'", "frame-ancestors 'none'", "object-src 'none'", "base-uri 'self'", "form-action 'self'"]) expect(a).toContain(d);
  expect(a).not.toMatch(/script-src[^;]*'unsafe-inline'/);
});

test("in development there is no CSP (the dev server needs eval and the mock worker)", () => {
  vi.stubEnv("NODE_ENV", "development");
  expect(proxy(page()).headers.get("Content-Security-Policy")).toBeNull();
});

test("in production a page without a session cookie goes to sign-in before any of the app is sent", () => {
  vi.stubEnv("NODE_ENV", "production");
  const r = proxy(new NextRequest("http://localhost/invoices/7?tab=x"));
  expect(r.status).toBe(307);
  expect(r.headers.get("location")).toBe("http://localhost/login?next=%2Finvoices%2F7%3Ftab%3Dx");
  // the sign-in page itself is served, or there would be no way in
  expect(proxy(new NextRequest("http://localhost/login?next=%2Ffiles")).headers.get("location")).toBeNull();
});

test("under a base path the sign-in redirect and its next stay inside it", () => {
  vi.stubEnv("NODE_ENV", "production");
  const r = proxy(new NextRequest("http://localhost/sub/files", { nextConfig: { basePath: "/sub" } }));
  expect(r.headers.get("location")).toBe("http://localhost/sub/login?next=%2Fsub%2Ffiles");
  expect(proxy(new NextRequest("http://localhost/sub/login", { nextConfig: { basePath: "/sub" } })).headers.get("location")).toBeNull();
});

test("in development (the mock API has no cookies) pages are never redirected", () => {
  vi.stubEnv("NODE_ENV", "development");
  expect(proxy(new NextRequest("http://localhost/files")).headers.get("location")).toBeNull();
});
