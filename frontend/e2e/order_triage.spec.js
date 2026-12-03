import { expect, test } from "@playwright/test";

const backend = "http://127.0.0.1:8002";

test.skip(!process.env.TEST_DEMO_POSTGREST_PORT,
  "Set TEST_DEMO_POSTGREST_PORT and TEST_DEMO_GATEWAY_SECRET for a seeded disposable local PostgREST database.");

test.beforeAll(async ({ request }) => {
  const preflight = await request.get(`${backend}/api/test/e2e/order-triage-prerequisite`);
  expect(preflight.ok(), `Order triage gateway preflight failed: ${await preflight.text()}`).toBeTruthy();
});

async function startChat(page, customer) {
  const login = await page.request.post(`${backend}/api/v1/auth/dev-login`, { params: { email: customer.email } });
  expect(login.ok()).toBeTruthy();
  const { access_token } = await login.json();
  await page.addInitScript(({ customer, token }) => {
    localStorage.setItem("intellisupport_customer_app_jwt", token);
    localStorage.setItem("intellisupport_customer", JSON.stringify(customer));
  }, { customer, token: access_token });
  await page.goto("/chat");
}

test("Mira resumes D07 after refresh and gets an evidence request for the missing ear tips", async ({ page }) => {
  await startChat(page, { id: 3, name: "Mira", email: "demo03@example.test" });
  const help = page.getByRole("region", { name: "Order help" });
  await page.getByRole("button", { name: "Help with an order" }).click();
  await help.getByRole("button", { name: /Order #7 .*BassBuds TWS, USB-C Ethernet Hub/ }).click();
  await help.getByRole("button", { name: "Missing item or accessory" }).click();
  await expect(help.getByRole("checkbox", { name: /USB-C Ethernet Hub/ })).not.toBeChecked();
  await help.getByRole("checkbox", { name: /BassBuds TWS/ }).check();
  await expect(help.getByRole("spinbutton", { name: /Quantity for BassBuds TWS/ })).toHaveValue("1");
  await help.getByRole("button", { name: "Continue" }).click();

  await expect(help.getByRole("button", { name: "Ear tips" })).toBeVisible();
  expect((await page.request.post(`${backend}/api/test/e2e/reset`)).ok()).toBeTruthy();
  await page.reload();
  await help.getByRole("button", { name: "Ear tips" }).click();
  await expect(help.getByRole("heading", { name: "Claim summary" })).toBeVisible();
  await expect(help).toContainText("Order #7");
  await expect(help).toContainText("BassBuds TWS · Quantity 1 · Missing Ear tips");
  await expect(help).not.toContainText("USB-C Ethernet Hub");

  expect((await page.request.post(`${backend}/api/test/e2e/reset`)).ok()).toBeTruthy();
  await page.reload();
  await expect(help.getByRole("heading", { name: "Claim summary" })).toBeVisible();
  await expect(help).toContainText("BassBuds TWS · Quantity 1 · Missing Ear tips");
  await expect(page.getByPlaceholder("Type your message...")).toBeEnabled();
  await help.getByRole("button", { name: "Check next step" }).click();
  await expect(help.getByRole("heading", { name: "Evidence required" })).toBeVisible();
  await expect(help.getByRole("status")).toContainText("order number as proof of purchase");
  await expect(help.getByRole("status")).not.toContainText(/INR|₹|refund/i);
});

test("D19 directs the customer to specialist review while the payment is pending", async ({ page }) => {
  await startChat(page, { id: 8, name: "Ravi", email: "demo08@example.test" });
  const help = page.getByRole("region", { name: "Order help" });
  await page.getByRole("button", { name: "Help with an order" }).click();
  await help.getByRole("button", { name: /Order #19 .*delivered/ }).click();
  await help.getByRole("button", { name: "Damaged or defective product" }).click();
  await help.getByRole("checkbox").check();
  await help.getByRole("button", { name: "Continue" }).click();
  await help.getByRole("button", { name: "Check next step" }).click();
  await expect(help.getByRole("heading", { name: "Specialist review" })).toBeVisible();
  await expect(help.getByRole("status")).toContainText("payment is still pending");
  await expect(help.getByRole("status")).not.toContainText(/INR|₹|refund/i);
});
