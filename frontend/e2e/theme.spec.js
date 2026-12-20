import { expect, test } from "@playwright/test";

test("light is the default and the chosen theme persists with no hydration errors", async ({ page }) => {
  const warnings = [];
  page.on("pageerror", (error) => warnings.push(error.message));
  page.on("console", (message) => {
    if (["warning", "error"].includes(message.type()) &&
        !message.text().includes("[Fast Refresh]") &&
        !message.text().includes("[HMR]")) warnings.push(message.text());
  });

  await page.goto("/support");
  const theme = page.getByRole("button", { name: "Dark mode", exact: true });
  const root = page.locator("html");
  await expect(root).toHaveAttribute("data-theme", "light");
  await expect(theme).toHaveAttribute("aria-pressed", "false");
  await expect(page.locator("body")).toHaveCSS("background-color", "rgb(250, 250, 250)");
  await theme.click();
  await expect(root).toHaveAttribute("data-theme", "dark");
  await expect(theme).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("body")).toHaveCSS("background-color", "rgb(9, 9, 11)");

  await page.getByRole("link", { name: "Forgot password?" }).click();
  await expect(page.getByRole("heading", { name: "Reset your password" })).toBeVisible();
  await expect(root).toHaveAttribute("data-theme", "dark");
  await page.reload();
  await expect(theme).toHaveAttribute("aria-pressed", "true");
  await theme.click();
  await expect(root).toHaveAttribute("data-theme", "light");
  expect(warnings).toEqual([]);
});

test("a saved dark theme is applied before React hydration", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("support-team-theme", "dark"));
  await page.route(/\/_next\/.*\.js(?:\?|$)/, (route) => route.abort());
  await page.goto("/support");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await expect(page.locator("body")).toHaveCSS("background-color", "rgb(9, 9, 11)");
});

for (const route of ["/agent/customers", "/admin/logs"]) {
  test(`the workspace theme toggle is reachable on ${route}`, async ({ page }) => {
    await page.addInitScript(() => {
      const claims = btoa(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 }));
      localStorage.setItem("intellisupport_staff_app_jwt", `test.${claims}.test`);
      localStorage.setItem("intellisupport_staff_role", "admin");
    });
    await page.route("**/api/v1/customers**", (request) => request.fulfill({ json: [] }));
    await page.route("**/api/v1/admin/logs?**", (request) => request.fulfill({ json: { logs: [], total: 0 } }));
    await page.goto(route);
    await expect(page.locator("#workspace-content")).toBeVisible();
    await page.getByRole("button", { name: "Dark mode", exact: true }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  });
}
