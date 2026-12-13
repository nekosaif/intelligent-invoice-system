import { expect, test } from "@playwright/test";
import { mockBeforeLoad, open } from "./helpers";

async function signIn(page: import("@playwright/test").Page, password: string) {
  await page.getByLabel("Email").fill("m.okafor@northwind-finance.example");
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
}

test("signing in goes to the page in ?next", async ({ page }) => {
  await open(page, "/login?next=%2Fsearch", "Sign in");
  await signIn(page, "correct horse battery");
  await expect(page).toHaveURL(/\/search$/);
  await expect(page.getByRole("heading", { level: 1, name: "Search" })).toBeVisible();
});

test("a wrong password says so and stays on the form", async ({ page }) => {
  await open(page, "/login", "Sign in");
  await signIn(page, "wrong");
  await expect(page.getByText("Email or password is incorrect.")).toBeVisible();
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByLabel("Password")).toHaveAccessibleDescription("Email or password is incorrect.");
});

test("an off-site ?next is ignored", async ({ page }) => {
  await open(page, "/login?next=%2F%2Fevil.example%2Fx", "Sign in");
  await signIn(page, "correct horse battery");
  await expect(page).toHaveURL(/localhost:\d+\/files$/);
});

test("signing out returns to the sign-in page", async ({ page }) => {
  await open(page, "/files", "Files");
  await expect(page.getByText("m.okafor@northwind-finance.example")).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
});

test("a protected page without a session redirects to sign-in and back", async ({ page }) => {
  // Signed out until a login succeeds; sessionStorage carries that across the full page loads.
  await mockBeforeLoad(page, (m) => {
    m.worker.use(
      m.http.post("/api/v1/auth/login", () => { sessionStorage.setItem("e2e-signed-in", "1"); }), // falls through to the mock
      m.http.all("/api/v1/*", ({ request }) => {
        if (sessionStorage.getItem("e2e-signed-in") || request.url.endsWith("/auth/login")) return;
        return m.HttpResponse.json({ code: "unauthorized" }, { status: 401 });
      }),
    );
  }, null);
  await page.goto("/invoices/inv-nw-4");
  await expect(page).toHaveURL(/\/login\?next=%2Finvoices%2Finv-nw-4$/);
  await signIn(page, "correct horse battery");
  await expect(page).toHaveURL(/\/invoices\/inv-nw-4$/);
  await expect(page.getByRole("heading", { level: 1, name: "KFM-2026-1187" })).toBeVisible();
});
