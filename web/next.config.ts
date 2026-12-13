import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: "standalone",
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
