// @vitest-environment node
import { NextRequest } from "next/server";
import { proxy } from "@/proxy";

const page = () => new NextRequest("http://localhost/files");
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
