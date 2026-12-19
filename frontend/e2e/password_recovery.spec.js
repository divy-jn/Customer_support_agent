import { expect, test } from "@playwright/test";

const auth = "https://auth.example.test/auth/v1";
const email = "gina@example.test";
const password = "replacement-test-password";
const code = "348291";

async function fillResetForm(page) {
  await page.getByLabel("Account email").fill(email);
  await page.getByLabel("Reset code").fill(code);
  await page.getByLabel("New password", { exact: true }).fill(password);
  await page.getByLabel("Confirm new password").fill(password);
}

for (const portal of ["/support", "/agent", "/admin"]) {
  test(`demo reset saves and returns to the login for ${portal}`, async ({ page }) => {
    const calls = [];
    await page.route(`${auth}/**`, async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      calls.push(path);
      if (path.endsWith("/verify")) {
        expect(request.postDataJSON()).toEqual({ email, token: code, type: "recovery" });
        await route.fulfill({ json: { access_token: "verified-demo-session" } });
      } else if (path.endsWith("/user")) {
        expect(request.method()).toBe("PUT");
        expect(request.headers().authorization).toBe("Bearer verified-demo-session");
        expect(request.postDataJSON()).toEqual({ password });
        await route.fulfill({ json: {} });
      } else {
        await route.abort();
      }
    });
    await page.goto(portal);
    await page.getByRole("link", { name: "Forgot password?" }).click();
    await fillResetForm(page);
    await page.getByRole("button", { name: "Save password" }).click();
    await expect(page.getByRole("button", { name: "Sign in", exact: true })).toBeVisible();
    expect(new URL(page.url()).pathname).toBe(portal);
    await expect(page.getByRole("status").filter({ hasText: "Password updated." })).toBeVisible();
    expect(calls).toEqual(["/auth/v1/verify", "/auth/v1/user"]);
  });
}

test("mismatched passwords and invalid reset codes cannot update the password", async ({ page }) => {
  const calls = [];
  await page.route(`${auth}/**`, async (route) => {
    calls.push(new URL(route.request().url()).pathname);
    await route.fulfill({ status: 403, json: {} });
  });
  await page.goto("/reset-password");
  await fillResetForm(page);
  await page.getByLabel("Confirm new password").fill("different");
  await page.getByRole("button", { name: "Save password" }).click();
  const alert = page.getByRole("main").getByRole("alert");
  await expect(alert).toContainText("do not match");
  expect(calls).toEqual([]);
  await page.getByLabel("Confirm new password").fill(password);
  await page.getByRole("button", { name: "Save password" }).click();
  await expect(alert).toContainText("reset code");
  expect(calls).toEqual(["/auth/v1/verify"]);
});

test("retrying a weak password reuses verification only for the same account", async ({ page }) => {
  const emails = [];
  await page.route(`${auth}/verify`, async (route) => {
    emails.push(route.request().postDataJSON().email);
    await route.fulfill({ json: { access_token: "verified-demo-session" } });
  });
  await page.route(`${auth}/user`, (route) =>
    route.fulfill({ status: 422, json: { code: "weak_password", msg: "Use a stronger password." } })
  );
  await page.goto("/reset-password");
  await fillResetForm(page);
  const save = page.getByRole("button", { name: "Save password" });
  for (const nextEmail of [email, email, "another@example.test"]) {
    if (nextEmail !== email) await page.getByLabel("Account email").fill(nextEmail);
    await save.click();
    await expect(page.getByRole("main").getByRole("alert")).toHaveText("Use a stronger password.");
  }
  expect(emails).toEqual([email, "another@example.test"]);
});
