import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: "standalone",
  // Served under a sub-path (e.g. /intelligent-invoice-system behind a shared host): set at build time.
  // Next prefixes routes, Link, router.push, redirect(), assets and the proxy matcher; hand-built URLs use
  // BASE_PATH from src/lib/api.ts. "" (unset) serves at the root.
  basePath: process.env.NEXT_PUBLIC_BASE_PATH ?? "",
  poweredByHeader: false,
  reactStrictMode: true,
  devIndicators: { position: "bottom-right" },
  agentRules: false,
  experimental: { agentUpgrade: false },
  // msw/browser has no Node build. The SSR pass of providers.tsx still resolves the (never run)
  // dynamic import, so point it at an empty module there. Mocks run in the browser, in dev only.
  turbopack: { resolveAlias: { "msw/browser": { browser: "msw/browser", default: "./src/mocks/ssr-stub.ts" } } },
};

export default nextConfig;
