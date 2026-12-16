import { NextResponse, type NextRequest } from "next/server";

/**
 * Per-request nonce CSP, so Next's inline hydration scripts run under a strict policy.
 * Caddy adds its strict CSP to /api/* only (contracts §6).
 * A page request without a session cookie goes straight to sign-in, so the app shell is never sent to
 * a signed-out visitor; an expired session (cookie still there) is AppShell's job.
 * ponytail: production only; dev needs eval and the MSW worker, and the mock API sets no cookie.
 */
export function proxy(request: NextRequest) {
  if (process.env.NODE_ENV !== "production") return NextResponse.next();
  const { pathname, search, basePath } = request.nextUrl;
  if (pathname !== "/login" && !request.cookies.has("__Host-session")) {
    const login = request.nextUrl.clone();
    login.pathname = "/login";
    login.search = `?next=${encodeURIComponent(basePath + pathname + search)}`;
    return NextResponse.redirect(login);
  }
  const nonce = Buffer.from(crypto.randomUUID()).toString("base64");
  // Exactly contracts §6. 'unsafe-inline' styles: Next's error pages and Radix set inline styles.
  const csp = [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' blob: data:",
    "connect-src 'self'",
    "frame-ancestors 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "object-src 'none'",
  ].join("; ");
  const headers = new Headers(request.headers);
  headers.set("x-nonce", nonce);
  headers.set("Content-Security-Policy", csp);
  const res = NextResponse.next({ request: { headers } });
  res.headers.set("Content-Security-Policy", csp);
  return res;
}

export const config = {
  matcher: [{
    source: "/((?!api|_next/static|_next/image|favicon.ico|icon.svg).*)",
    missing: [{ type: "header", key: "next-router-prefetch" }, { type: "header", key: "purpose", value: "prefetch" }],
  }],
};
