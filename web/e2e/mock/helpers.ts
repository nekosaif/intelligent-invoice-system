import { expect, type Page } from "@playwright/test";
import type { MockHook } from "../../src/mocks/browser";

// The mock API lives in the page (MSW): its state resets on every full page load, and page.route never sees
// its requests. Tests change its answers through window.__mock (src/mocks/browser.ts).

type Override<A> = (m: MockHook, arg: A) => void;

/** Override handlers before the app's first request, on this and every later full load of the page. */
export async function mockBeforeLoad<A>(page: Page, fn: Override<A>, arg: A) {
  await page.addInitScript({ content: `window.__mockSetup = (m) => (${fn.toString()})(m, ${JSON.stringify(arg)});` });
}

/** Override handlers in the page as it is now (after the app has started). */
export async function mockNow<A>(page: Page, fn: Override<A>, arg: A) {
  await page.waitForFunction(() => !!window.__mock);
  await page.evaluate(({ src, arg }) => new Function("m", "arg", `(${src})(m, arg)`)(window.__mock, arg), { src: fn.toString(), arg });
}

/** Records every dialog (confirm, alert, beforeunload) and answers it with `accept`. */
export function recordDialogs(page: Page, accept = false) {
  const seen: { type: string; message: string }[] = [];
  page.on("dialog", (d) => { seen.push({ type: d.type(), message: d.message() }); void (accept ? d.accept() : d.dismiss()); });
  return seen;
}

/** Opens a screen and waits for its heading, which also means the mock API is up. */
export async function open(page: Page, path: string, heading: string | RegExp) {
  await page.goto(path);
  await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
}
