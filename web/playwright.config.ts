import { defineConfig, devices } from "@playwright/test";

// Two projects (README, "Testing"):
//   mock  - the Next dev server with the MSW mock API on a spare port; no backend needed.
//   stack - the running compose stack through Caddy (BASE_URL), smoke only; skips itself when the stack is down.
// E2E_BASE_PATH set (pnpm e2e:basepath) swaps `mock` for `mock-basepath`: the same mock server built with that
// Next basePath, and e2e/basepath only. Its own run: Next allows one dev server per folder.
const MOCK_PORT = Number(process.env.E2E_MOCK_PORT ?? 3210);
const MOCK_URL = `http://localhost:${MOCK_PORT}`;
const STACK_URL = process.env.BASE_URL ?? "https://localhost:8443";
const runsMock = !process.argv.some((a) => a === "--project=stack" || a === "stack");
const BASE_PATH = process.env.E2E_BASE_PATH ?? "";

export default defineConfig({
  outputDir: "test-results",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  workers: process.env.CI ? 2 : undefined,
  reporter: [["list"]],
  expect: { timeout: 10_000 },
  use: {
    ...devices["Desktop Chrome"],
    viewport: { width: 1440, height: 900 },
    locale: "en-GB",
    timezoneId: "Europe/London",
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
  },
  projects: [
    BASE_PATH
      ? { name: "mock-basepath", testDir: "e2e/basepath", use: { baseURL: MOCK_URL } }
      : { name: "mock", testDir: "e2e/mock", use: { baseURL: MOCK_URL } },
    { name: "stack-setup", testDir: "e2e/stack", testMatch: /stack\.setup\.ts/, use: { baseURL: STACK_URL, ignoreHTTPSErrors: true } },
    {
      name: "stack", testDir: "e2e/stack", dependencies: ["stack-setup"],
      use: { baseURL: STACK_URL, ignoreHTTPSErrors: true },
    },
  ],
  // Only the mock project needs a local server. `msw init` writes the worker script the mock needs.
  webServer: runsMock ? {
    command: `pnpm exec msw init public --save=false && pnpm exec next dev -p ${MOCK_PORT}`,
    env: { NEXT_PUBLIC_MOCK_API: "1", NEXT_PUBLIC_BASE_PATH: BASE_PATH },
    url: `${MOCK_URL}${BASE_PATH}/login`,
    // only when asked: a different server on the port (a production build, the stack) must never be tested by mistake
    reuseExistingServer: process.env.E2E_REUSE_SERVER === "1",
    timeout: 120_000,
    stdout: "ignore",
  } : undefined,
});
