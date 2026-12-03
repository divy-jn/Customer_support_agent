import { expect, test } from "@playwright/test";

const backend = "http://127.0.0.1:8002";
const photoEndpoint = /\/api\/v1\/claims\/([^/]+)\/photos$/;
const validPhoto = {
  name: "packaging.png",
  mimeType: "image/png",
  buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAABQAAAAKCAIAAAA7N+mxAAAAGElEQVR4nGP8z0A+YKJAL8OoZhLBEA0wAHjzAROsNY7ZAAAAAElFTkSuQmCC", "base64"),
};

test.skip(!process.env.TEST_DEMO_POSTGREST_PORT,
  "Set TEST_DEMO_POSTGREST_PORT and TEST_DEMO_GATEWAY_SECRET for a seeded disposable local PostgREST database.");

test.beforeAll(async ({ request }) => {
  const preflight = await request.get(`${backend}/api/test/e2e/order-triage-prerequisite`);
  expect(preflight.ok(), `Order triage gateway preflight failed: ${await preflight.text()}`).toBeTruthy();
  await expectReceiptCount(request, "00000000-0000-0000-0000-000000000000", 0);
});

test.beforeEach(async ({ request }) => {
  const reset = await request.post(`${backend}/api/test/e2e/reset`, { params: { reset_order_help_budget: true } });
  expect(reset.ok()).toBeTruthy();
});

async function expectReceiptCount(request, claimId, count) {
  const result = await request.get(`${backend}/api/test/e2e/claim-photo-receipts/${claimId}`);
  expect(result.ok(), `Photo database check failed: ${await result.text()}`).toBeTruthy();
  expect(await result.json()).toEqual({ count });
}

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

async function openD07(page, { verifyClaimRestore = false } = {}) {
  await startChat(page, { id: 3, name: "Mira", email: "demo03@example.test" });
  const help = page.getByRole("region", { name: "Order help" });
  await page.getByRole("button", { name: "Help with an order" }).click();
  await help.getByRole("button", { name: /Order #7 .*BassBuds TWS, USB-C Ethernet Hub/ }).click();
  await help.getByRole("button", { name: "Missing item or accessory" }).click();
  await expect(help.getByRole("checkbox", { name: /USB-C Ethernet Hub/ })).not.toBeChecked();
  await help.getByRole("checkbox", { name: /BassBuds TWS/ }).check();
  await expect(help.getByRole("spinbutton", { name: /Quantity for BassBuds TWS/ })).toHaveValue("1");
  await help.getByRole("button", { name: "Continue" }).click();

  const earTips = help.getByRole("button", { name: "Ear tips" });
  await expect(earTips).toBeVisible();
  if (verifyClaimRestore) {
    expect((await page.request.post(`${backend}/api/test/e2e/reset`)).ok()).toBeTruthy();
    await page.reload();
  }
  await earTips.click();
  await expect(help.getByRole("heading", { name: "Claim summary" })).toBeVisible();
  await expect(help).toContainText("Order #7");
  await expect(help).toContainText("BassBuds TWS · Quantity 1 · Missing Ear tips");
  await expect(help).not.toContainText("USB-C Ethernet Hub");

  if (verifyClaimRestore) {
    expect((await page.request.post(`${backend}/api/test/e2e/reset`)).ok()).toBeTruthy();
    await page.reload();
    await expect(help).toContainText("BassBuds TWS · Quantity 1 · Missing Ear tips");
    await expect(page.getByPlaceholder("Type your message...")).toBeEnabled();
  }
  await expect(help.getByRole("button", { name: "Upload photos", exact: true })).toHaveCount(0);
  await help.getByRole("button", { name: "Check next step" }).click();
  await expect(help.getByRole("heading", { name: "Evidence required" })).toBeVisible();
  await expect(help).toContainText("BassBuds TWS packaging and the contents you still have");
  await expect(help).toContainText("If the packing slip is unavailable, you can use your order number as proof of purchase.");
  await expect(help).not.toContainText(/INR|₹|refund/i);
  await help.getByRole("button", { name: "Upload photos", exact: true }).click();
  await expect(help.getByText("Choose 1–4 still JPEG or PNG photos, up to 5 MiB each and 12 MiB total.")).toBeVisible();
  await expect(help.getByText("Choose photos", { exact: true })).toBeVisible();
  await expect(help.getByLabel("Choose photos")).toHaveAttribute("multiple", "");
  return help;
}

test("Mira restores D07, corrects her photo selection, and restores the receipt on refresh", async ({ page }) => {
  const help = await openD07(page, { verifyClaimRestore: true });
  const picker = help.getByLabel("Choose photos");
  const submit = help.getByRole("button", { name: "Submit photos" });
  await picker.setInputFiles([
    validPhoto,
    { name: "receipt.pdf", mimeType: "application/pdf", buffer: Buffer.from("not a photo") },
  ]);
  await expect(help.getByRole("alert")).toHaveText("Choose JPEG or PNG photos.");
  await expect(submit).toBeDisabled();

  await picker.setInputFiles([
    validPhoto,
    { name: "contents.png", mimeType: "image/png", buffer: Buffer.from("not a photo") },
  ]);
  const rejectedPromise = page.waitForResponse((response) =>
    photoEndpoint.test(response.url()) && response.request().method() === "POST");
  await submit.click();
  const rejected = await rejectedPromise;
  expect(rejected.status()).toBe(422);
  await expect(help.getByRole("alert")).toHaveText("Each photo must be a valid still JPEG or PNG.");
  await expect(help.getByText("Photos received", { exact: true })).toHaveCount(0);
  await help.getByRole("button", { name: "Remove contents.png" }).click();
  await expect(help.getByRole("alert")).toHaveCount(0);

  const acceptedPromise = page.waitForResponse((response) =>
    photoEndpoint.test(response.url()) && response.request().method() === "POST");
  await submit.click();
  const accepted = await acceptedPromise;
  expect(accepted.status(), await accepted.text()).toBe(200);
  expect(accepted.request().headers()["idempotency-key"]).not.toBe(rejected.request().headers()["idempotency-key"]);
  const receipt = await accepted.json();
  expect(receipt.photo_count).toBe(1);
  await expect(help.getByText("Photos received", { exact: true })).toBeVisible();
  await expectReceiptCount(page.request, accepted.url().match(photoEndpoint)[1], 1);

  const restoredPromise = page.waitForResponse((response) =>
    response.url() === accepted.url() && response.request().method() === "GET");
  await page.reload();
  expect(await (await restoredPromise).json()).toEqual(receipt);
  await expect(help.getByText("Photos received", { exact: true })).toBeVisible();
  await expect(help.getByRole("button", { name: "Upload photos", exact: true })).toHaveCount(0);

  await page.getByRole("button", { name: "Help with an order" }).click();
  await help.getByRole("button", { name: /Order #9 .*delivered/ }).click();
  await expect(help).toContainText("Order #9");
  await expect(help.getByText("Photos received", { exact: true })).toHaveCount(0);
});

test("Mira retries the same ordered batch and recovers a committed receipt after its response is lost", async ({ page }) => {
  const help = await openD07(page);
  const posts = [];
  let committed;
  let release;
  const holdResponse = new Promise((resolve) => { release = resolve; });
  await page.route(photoEndpoint, async (route) => {
    if (route.request().method() !== "POST") return route.continue();
    posts.push(route.request());
    if (posts.length === 1) return route.abort("connectionreset");
    const response = await route.fetch({ maxRetries: 0 });
    expect(response.status(), await response.text()).toBe(200);
    committed = await response.json();
    await holdResponse;
    await route.abort("connectionreset");
  });
  try {
    await help.getByLabel("Choose photos").setInputFiles([
      validPhoto,
      { ...validPhoto, name: "remaining-contents.png" },
    ]);
    await help.getByRole("button", { name: "Submit photos" }).click();
    await expect(help.getByRole("alert")).toContainText("couldn’t confirm the upload");
    await expect(help.getByRole("list", { name: "Selected photos" })).toContainText("remaining-contents.png");
    const retry = help.getByRole("button", { name: "Retry photos" });
    await retry.click();
    await expect(help.getByText("Uploading…", { exact: true })).toBeVisible();
    await expect(help.getByRole("button", { name: "Submit photos" })).toBeDisabled();
    await expect(help.getByText("Photos received", { exact: true })).toHaveCount(0);
    await expect.poll(() => committed?.photo_count).toBe(2);
    expect(posts).toHaveLength(2);
    const keys = posts.map((request) => request.headers()["idempotency-key"]);
    expect(keys[0]).toMatch(/^[0-9a-f-]{36}$/);
    expect(keys[1]).toBe(keys[0]);

    const recoveredPromise = page.waitForResponse((response) =>
      response.url() === posts[1].url() && response.request().method() === "GET" &&
      response.request().headers()["idempotency-key"] === keys[1]);
    release();
    expect(await (await recoveredPromise).json()).toEqual(committed);
    await expect(help.getByText("Photos received", { exact: true })).toBeVisible();
    expect(posts).toHaveLength(2);
    await expectReceiptCount(page.request, posts[1].url().match(photoEndpoint)[1], 1);
    await page.reload();
    await expect(help.getByText("Photos received", { exact: true })).toBeVisible();
    const otherLogin = await page.request.post(`${backend}/api/v1/auth/dev-login`, {
      params: { email: "demo08@example.test" },
    });
    expect(otherLogin.ok()).toBeTruthy();
    const { access_token } = await otherLogin.json();
    await page.evaluate((newToken) => {
      const key = "intellisupport_customer_app_jwt";
      const oldValue = localStorage.getItem(key);
      localStorage.setItem(key, newToken);
      window.dispatchEvent(new StorageEvent("storage", { key, oldValue, newValue: newToken }));
    }, access_token);
    await expect(help).toHaveCount(0);
  } finally {
    release();
  }
});

test("concurrent D07 tabs recover only their own photo batch", async ({ page, context }) => {
  const helpA = await openD07(page);
  const tabB = await context.newPage();
  await tabB.goto("/chat");
  const helpB = tabB.getByRole("region", { name: "Order help" });
  await expect(helpB).toContainText("BassBuds TWS · Quantity 1 · Missing Ear tips");
  await helpB.getByRole("button", { name: "Check next step" }).click();
  await helpB.getByRole("button", { name: "Upload photos", exact: true }).click();

  await helpA.getByLabel("Choose photos").setInputFiles(validPhoto);
  await helpB.getByLabel("Choose photos").setInputFiles({
    name: "ear-tip-contents.png",
    mimeType: "image/png",
    buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAA8AAAAKCAIAAADkeZOuAAAAGklEQVR4nGNkYPjPQDRgIl4pw6hqbICWIQgA2woBE5jXWw0AAAAASUVORK5CYII=", "base64"),
  });
  const submitA = helpA.getByRole("button", { name: "Submit photos" });
  const submitB = helpB.getByRole("button", { name: "Submit photos" });
  await expect(submitA).toBeEnabled();
  await expect(submitB).toBeEnabled();

  let interruptB;
  const holdB = new Promise((resolve) => { interruptB = resolve; });
  let bPosts = 0;
  await tabB.route(photoEndpoint, async (route) => {
    if (route.request().method() !== "POST" || ++bPosts !== 1) return route.continue();
    await holdB;
    await route.abort("connectionreset");
  });
  try {
    const firstBPromise = tabB.waitForRequest((request) => photoEndpoint.test(request.url()) && request.method() === "POST");
    await submitB.click();
    const firstB = await firstBPromise;
    const bKey = firstB.headers()["idempotency-key"];

    const responseAPromise = page.waitForResponse((response) =>
      response.url() === firstB.url() && response.request().method() === "POST");
    await submitA.click();
    const responseA = await responseAPromise;
    expect(responseA.ok(), await responseA.text()).toBeTruthy();
    const receiptA = await responseA.json();
    const aKey = responseA.request().headers()["idempotency-key"];
    expect(aKey).not.toBe(bKey);
    await expect(helpA.getByText("Photos received", { exact: true })).toBeVisible();

    const claimId = firstB.url().match(photoEndpoint)[1];
    await expectReceiptCount(page.request, claimId, 1);
    const missingBPromise = tabB.waitForResponse((response) =>
      response.url() === firstB.url() && response.request().method() === "GET");
    interruptB();
    const missingB = await missingBPromise;
    expect(missingB.request().headers()["idempotency-key"]).toBe(bKey);
    expect(await missingB.json()).toEqual({ status: "awaiting_photos" });
    await expect(helpB.getByRole("list", { name: "Selected photos" })).toContainText("ear-tip-contents.png");
    await expect(helpB.getByText("Photos received", { exact: true })).toHaveCount(0);

    const responseBPromise = tabB.waitForResponse((response) =>
      response.url() === firstB.url() && response.request().method() === "POST");
    await helpB.getByRole("button", { name: "Retry photos" }).click();
    const responseB = await responseBPromise;
    expect(responseB.request().headers()["idempotency-key"]).toBe(bKey);
    expect(responseB.ok(), await responseB.text()).toBeTruthy();
    const receiptB = await responseB.json();
    expect(receiptB.receipt_id).not.toBe(receiptA.receipt_id);
    await expect(helpB.getByText("Photos received", { exact: true })).toBeVisible();
    expect(bPosts).toBe(2);

    const authorization = firstB.headers().authorization;
    for (const [key, receipt] of [[aKey, receiptA], [bKey, receiptB]]) {
      const result = await page.request.get(firstB.url(), {
        headers: { Authorization: authorization, "Idempotency-Key": key },
      });
      expect(result.ok(), await result.text()).toBeTruthy();
      expect(await result.json()).toEqual(receipt);
    }
    // Both keys resolve to distinct receipts and there are only two rows for the claim.
    await expectReceiptCount(page.request, claimId, 2);
  } finally {
    interruptB();
  }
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
  await expect(help.getByRole("button", { name: "Upload photos", exact: true })).toHaveCount(0);
  await expect(help.getByText("Photos received", { exact: true })).toHaveCount(0);
});
