import { expect, test } from "@playwright/test";

const staffToken = () => {
  const claims = Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url");
  return `test.${claims}.test`;
};

test("workspace menu signs out both tabs and keeps the route protected after reload", async ({ context, page, isMobile }) => {
  const token = staffToken();
  await context.route("https://auth.example.test/auth/v1/token?grant_type=password", (route) =>
    route.fulfill({ json: { access_token: "supabase-test-token" } }));
  await context.route("**/api/auth/supabase/exchange", (route) =>
    route.fulfill({ json: { access_token: token, principal: { role: "agent" } } }));
  await context.route("**/api/v1/customers", (route) => route.fulfill({ json: [] }));

  await page.goto("/agent/customers");
  await page.getByLabel("Email", { exact: true }).fill("agent@example.test");
  await page.getByLabel("Password", { exact: true }).fill("test-only-password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();

  if (isMobile) {
    const menu = page.getByRole("button", { name: "Menu" });
    await menu.click();
    const drawer = page.getByRole("dialog", { name: "Support workspace" });
    await expect(drawer).toBeVisible();
    await expect(drawer.getByRole("link", { name: "Customers" })).toHaveAttribute("aria-current", "page");
    await page.keyboard.press("Escape");
    await expect(drawer).toBeHidden();
    await expect(menu).toBeFocused();
    await menu.click();
  } else {
    await expect(page.getByRole("link", { name: "Customers" })).toHaveAttribute("aria-current", "page");
  }

  const second = await context.newPage();
  await second.goto("/agent/customers");
  await expect(second.getByRole("main")).toContainText("Customers");
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Staff sign-in" })).toBeFocused();
  await expect(second.getByRole("heading", { name: "Staff sign-in" })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Staff sign-in" })).toBeVisible();
});

test("an expiring staff session closes the workspace without waiting for an API failure", async ({ page }) => {
  await page.clock.install();
  await page.addInitScript(() => {
    const claims = btoa(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 60 }));
    localStorage.setItem("intellisupport_staff_app_jwt", `test.${claims}.test`);
    localStorage.setItem("intellisupport_staff_role", "agent");
  });
  await page.route("**/api/v1/customers", (route) => route.fulfill({ json: [] }));
  await page.goto("/agent/customers");
  await expect(page.getByRole("main")).toContainText("Customers");
  await page.clock.fastForward(65000);
  await expect(page.getByRole("heading", { name: "Staff sign-in" })).toBeVisible();
});

test("switching staff accounts in another tab reloads the workspace", async ({ context, page }) => {
  const first = staffToken();
  const second = first.replace(/\.test$/, ".second");
  await page.addInitScript((token) => {
    localStorage.setItem("intellisupport_staff_app_jwt", token);
    localStorage.setItem("intellisupport_staff_role", "agent");
  }, first);
  await context.route("**/api/v1/customers", async (route) => {
    const oldAccount = route.request().headers().authorization === `Bearer ${first}`;
    await route.fulfill({ json: [{ id: oldAccount ? 1 : 2, name: oldAccount ? "First customer" : "Second customer" }] });
  });
  await page.goto("/agent/customers");
  await expect(page.getByRole("button", { name: /First customer/ })).toBeVisible();

  const otherTab = await context.newPage();
  await otherTab.goto("/reset-password");
  await otherTab.evaluate((token) => localStorage.setItem("intellisupport_staff_app_jwt", token), second);

  await expect(page.getByRole("button", { name: /Second customer/ })).toBeVisible();
  await expect(page.getByRole("button", { name: /First customer/ })).toHaveCount(0);
});
