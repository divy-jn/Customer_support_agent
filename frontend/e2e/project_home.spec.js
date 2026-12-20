import { test, expect } from "@playwright/test";

test("the public overview explains the project without starting a support session", async ({ page }) => {
  const requests = [];
  page.on("websocket", (socket) => {
    if (new URL(socket.url()).pathname.startsWith("/ws/")) requests.push(socket.url());
  });
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/")) requests.push(request.url());
  });
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1 })).toHaveAccessibleName("Customer Support Agent");
  await expect.poll(() => page.locator("main img").evaluate((img) => img.naturalWidth)).toBeGreaterThan(0);
  const map = page.getByRole("figure");
  await map.getByRole("button", { name: "Orders", exact: true }).click();
  await expect(map.getByText(/Order tools check ownership/)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(map.getByText(/Order tools check ownership/)).toBeHidden();
  await page.getByRole("main").getByRole("link", { name: "How it works" }).click();
  await expect(page).toHaveURL(/#design$/);
  const path = page.getByRole("list", { name: "Request path" });
  await expect(path).toContainText("Read order");
  await page.getByRole("button", { name: "Cancel an order" }).click();
  await expect(path).toContainText("Confirm order");
  await expect(page.getByText(/Order #1043 shipped/)).toBeVisible();
  await map.getByRole("button", { name: "Customer", exact: true }).click();
  await expect(map.getByText(/customer picks a reason/)).toBeVisible();
  await page.getByRole("button", { name: "Ask for a human" }).click();
  await expect(path).toContainText("Agent joins");
  await expect(map.getByText(/customer picks a reason/)).toBeHidden();
  await map.getByRole("button", { name: "WebSocket" }).click();
  await expect(map.getByText(/Automated replies pause/)).toBeVisible();
  await page.getByRole("button", { name: "Track an order" }).click();
  await expect(page.getByText(/TRK1042/)).toBeVisible();
  await page.getByRole("link", { name: "Try the demo" }).click();
  await expect(page).toHaveURL(/#portals$/);
  await page.getByRole("button", { name: "Dark mode" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(requests).toEqual([]);
});

for (const [role, path, heading, action] of [
  ["Customer", "/support", "Sign in for support", "Log in as test customer"],
  ["Agent", "/agent", "Staff sign-in", "Open agent dashboard as test administrator"],
  ["Admin", "/admin", "Administrator sign-in", "Log in as test administrator"],
]) {
  test(role + " opens the original portal login and test account", async ({ page }) => {
    await page.goto("/");
    await page.getByRole("link", { name: role + " portal", exact: true }).click();
    await expect(page).toHaveURL(path);
    await expect(page.getByRole("heading", { name: heading })).toBeVisible();
    await expect(page.getByRole("button", { name: action })).toBeEnabled();
  });
}

test("old chat links preserve query parameters and the sign-in screen links back home", async ({ page }) => {
  await page.goto("/chat?password=updated");
  await expect(page).toHaveURL("/support?password=updated");
  await expect(page.getByText(/Password updated/)).toBeVisible();
  await page.getByRole("link", { name: /Project home/ }).click();
  await expect(page).toHaveURL("/");
});
