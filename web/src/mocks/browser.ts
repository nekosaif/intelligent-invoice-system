import { setupWorker } from "msw/browser";
import { http, HttpResponse } from "msw/http";
import { BASE_PATH } from "@/lib/api";
import { handlers } from "./handlers";

let started: Promise<unknown> | undefined;

/** What Playwright (e2e/mock) gets to swap handlers with: page.route never sees requests the worker answers. */
export interface MockHook { worker: ReturnType<typeof setupWorker>; http: typeof http; HttpResponse: typeof HttpResponse }
declare global { interface Window { __mock?: MockHook; __mockSetup?: (m: MockHook) => void } }

/** Idempotent: React strict mode runs effects twice in development. */
export function startMocks() {
  if (!started) {
    const worker = setupWorker(...handlers);
    // e2e hook: an init script may override handlers before the app's first request; tests can also do it later.
    window.__mock = { worker, http, HttpResponse };
    window.__mockSetup?.(window.__mock);
    // public/ is served under the base path, so the worker script is too.
    started = worker.start({ onUnhandledFrame: "bypass", quiet: true, serviceWorker: { url: `${BASE_PATH}/mockServiceWorker.js` } });
  }
  return started;
}
