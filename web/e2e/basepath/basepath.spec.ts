import { expect, test } from "@playwright/test";

// The app built with a Next basePath (pnpm e2e:basepath): pages, assets, API calls and redirects stay under it.
const BASE = process.env.E2E_BASE_PATH!;

test("under a base path: sign in, then the file list", async ({ page, baseURL }) => {
  // every request to the app's own origin (pages, assets, the API, the mock worker) stays under the base path;
  // /__nextjs_* is the dev server's own overlay, absent from a build
  const outside: string[] = [];
  page.on("request", (r) => { const u = new URL(r.url()); if (u.origin === new URL(baseURL!).origin && !u.pathname.startsWith(`${BASE}/`) && u.pathname !== BASE && !u.pathname.startsWith("/__nextjs")) outside.push(u.pathname); });

  await page.goto(`${BASE}/login?next=${encodeURIComponent(`${BASE}/files`)}`);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByLabel("Email").fill("m.okafor@northwind-finance.example");
  await page.getByLabel("Password").fill("correct horse battery");
  const login = page.waitForRequest((r) => r.url().endsWith(`${BASE}/api/v1/auth/login`));
  await page.getByRole("button", { name: "Sign in" }).click();
  await login;

  await expect(page).toHaveURL(new RegExp(`${BASE}/files$`));
  await expect(page.getByRole("heading", { level: 1, name: "Files" })).toBeVisible();
  await expect(page.getByRole("link", { name: "northwind-invoices-nov.pdf", exact: true })).toHaveAttribute("href", `${BASE}/files/f-northwind`);
  expect(outside).toEqual([]);
});

test("the base path's root redirects to the file list, and the sign-in fallback stays inside", async ({ page }) => {
  await page.goto(BASE);
  await expect(page).toHaveURL(new RegExp(`${BASE}/files$`));
  await page.goto(`${BASE}/login?next=%2Fother-app%2Fx`);
  await page.getByLabel("Email").fill("m.okafor@northwind-finance.example");
  await page.getByLabel("Password").fill("correct horse battery");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(new RegExp(`${BASE}/files$`));
});
