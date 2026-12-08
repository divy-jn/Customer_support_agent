import { expect, test } from "@playwright/test";

const auth = "https://auth.example.test/auth/v1";
const email = "gina@example.test";
const password = "replacement-test-password";

for (const portal of ["/", "/agent", "/admin"]) {
  test(`users can request a recovery email from ${portal}`, async ({ page }) => {
    await page.route(`${auth}/recover?*`, async (route) => {
      const request = route.request();
      expect(request.method()).toBe("POST");
      expect(request.headers().apikey).toBe("sb_publishable_example_test");
      expect(new URL(request.url()).searchParams.get("redirect_to")).toBe(new URL("/reset-password", page.url()).href);
      expect(request.postDataJSON()).toEqual({ email });
      await route.fulfill({ json: {} });
    });
    await page.goto(portal);
    await page.getByRole("link", { name: "Forgot password?" }).click();
    await page.getByLabel("Account email").fill(email);
    await page.getByRole("button", { name: "Send reset link" }).click();
    await expect(page.getByRole("status").filter({ hasText: "If an account exists" })).toBeVisible();
  });
}

test("a verified recovery link updates the password without creating a portal session", async ({ page }) => {
  let updates = 0;
  await page.route(`${auth}/user`, async (route) => {
    updates++;
    expect(route.request().method()).toBe("PUT");
    expect(route.request().headers().authorization).toBe("Bearer test-recovery-token");
    expect(route.request().postDataJSON()).toEqual({ password });
    await route.fulfill({ json: {} });
  });
  await page.goto("/reset-password#type=recovery&access_token=test-recovery-token&refresh_token=test-refresh");
  await page.getByLabel("New password", { exact: true }).fill(password);
  await expect(page).toHaveURL(/\/reset-password$/);
  await page.getByLabel("Confirm new password").fill("different-value");
  await page.getByRole("button", { name: "Update password" }).click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveText("The passwords do not match.");
  expect(updates).toBe(0);
  await page.getByLabel("Confirm new password").fill(password);
  await page.getByRole("button", { name: "Update password" }).click();
  await expect(page.getByText("Your password was updated.", { exact: false })).toBeVisible();
  expect(updates).toBe(1);
  expect(await page.evaluate(() => Object.keys(localStorage).filter(key => key.endsWith("_app_jwt")))).toEqual([]);
});

test("an expired email link offers a fresh reset request", async ({ page }) => {
  await page.goto("/reset-password#error=access_denied&error_code=otp_expired");
  await expect(page.getByRole("main").getByRole("alert")).toContainText("expired");
  await expect(page.getByLabel("Account email")).toBeVisible();
  await expect(page.getByLabel("New password", { exact: true })).toHaveCount(0);
});

test("a rejected recovery token lets the user request a replacement", async ({ page }) => {
  await page.route(`${auth}/user`, (route) => route.fulfill({ status: 401, json: { code: "bad_jwt" } }));
  await page.goto("/reset-password#type=recovery&access_token=expired-token");
  await page.getByLabel("New password", { exact: true }).fill(password);
  await page.getByLabel("Confirm new password").fill(password);
  await page.getByRole("button", { name: "Update password" }).click();
  await expect(page.getByRole("main").getByRole("alert")).toContainText("expired");
  await page.getByRole("button", { name: "Request another reset link" }).click();
  await expect(page.getByLabel("Account email")).toBeVisible();
});
