import { errors, expect, test } from "@playwright/test";

const backend = "http://127.0.0.1:8002";
const photoEndpoint = /\/api\/v1\/claims\/([^/]+)\/photos$/;
const progressEndpoint = /\/api\/v1\/claims\/([^/]+)\/photo-receipts\/([^/]+)\/processing-status$/;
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
  return selectD07Evidence(page, { verifyClaimRestore });
}

async function selectD07Evidence(page, { verifyClaimRestore = false } = {}) {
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
    const recoveredProgress = page.waitForRequest(progressEndpoint);
    release();
    expect(await (await recoveredPromise).json()).toEqual(committed);
    expect((await recoveredProgress).url().match(progressEndpoint)[2]).toBe(committed.receipt_id);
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
  const bProgressRequests = [];
  tabB.on("request", (request) => {
    if (progressEndpoint.test(request.url())) bProgressRequests.push(request.url());
  });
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
    const progressAPromise = page.waitForRequest(progressEndpoint);
    await submitA.click();
    const responseA = await responseAPromise;
    expect(responseA.ok(), await responseA.text()).toBeTruthy();
    const receiptA = await responseA.json();
    expect((await progressAPromise).url().match(progressEndpoint)[2]).toBe(receiptA.receipt_id);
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
    expect(bProgressRequests).toHaveLength(0);

    const progressBPromise = tabB.waitForRequest(progressEndpoint);
    const responseBPromise = tabB.waitForResponse((response) =>
      response.url() === firstB.url() && response.request().method() === "POST");
    await helpB.getByRole("button", { name: "Retry photos" }).click();
    const responseB = await responseBPromise;
    expect(responseB.request().headers()["idempotency-key"]).toBe(bKey);
    expect(responseB.ok(), await responseB.text()).toBeTruthy();
    const receiptB = await responseB.json();
    expect(receiptB.receipt_id).not.toBe(receiptA.receipt_id);
    expect((await progressBPromise).url().match(progressEndpoint)[2]).toBe(receiptB.receipt_id);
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

async function fixturePhoto(page) {
  const base64 = await page.evaluate(() => {
    const canvas = document.createElement("canvas");
    canvas.width = 800;
    canvas.height = 600;
    const color = crypto.getRandomValues(new Uint8Array(3));
    const context = canvas.getContext("2d");
    context.fillStyle = `rgb(${color.join(",")})`;
    context.fillRect(0, 0, canvas.width, canvas.height);
    return canvas.toDataURL("image/png").split(",")[1];
  });
  return { name: "d07-evidence.png", mimeType: "image/png", buffer: Buffer.from(base64, "base64") };
}

async function submitFixturePhoto(page, help) {
  await help.getByLabel("Choose photos").setInputFiles(await fixturePhoto(page));
  const posted = page.waitForResponse((response) =>
    photoEndpoint.test(response.url()) && response.request().method() === "POST");
  await help.getByRole("button", { name: "Submit photos" }).click();
  const response = await posted;
  expect(response.ok()).toBeTruthy();
  const { receipt_id } = await response.json();
  return { receiptId: receipt_id, uploadUrl: response.url() };
}

async function expectProgressPollingStopped(page) {
  const sent = await page.waitForRequest(progressEndpoint, { timeout: 2500 }).then(
    () => true,
    (error) => {
      if (error.name !== "TimeoutError") throw error;
      return false;
    },
  );
  expect(sent).toBe(false);
}

test("Mira sees receipt progress, retries a status failure, and restores review on refresh", async ({ page }) => {
  const help = await openD07(page);
  let posts = 0;
  let progressReads = 0;
  let fixtureStatus = "received";
  let failNextRead = false;
  page.on("request", (request) => {
    if (photoEndpoint.test(request.url()) && request.method() === "POST") posts += 1;
  });
  await page.route(progressEndpoint, async (route) => {
    if (++progressReads === 1) return route.continue();
    if (failNextRead) {
      failNextRead = false;
      return route.fulfill({ status: 503 });
    }
    const [, , receiptId] = route.request().url().match(progressEndpoint);
    return route.fulfill({ json: { receipt_id: receiptId, processing_status: fixtureStatus } });
  });

  const actualProgress = page.waitForResponse(progressEndpoint);
  const { receiptId, uploadUrl } = await submitFixturePhoto(page, help);
  const real = await actualProgress;
  const claimId = uploadUrl.match(photoEndpoint)[1];
  const [, requestedClaim, requestedReceipt] = real.url().match(progressEndpoint);
  expect([requestedClaim, requestedReceipt]).toEqual([claimId, receiptId]);
  const token = await page.evaluate(() => localStorage.getItem("intellisupport_customer_app_jwt"));
  expect(real.request().headers().authorization).toBe(`Bearer ${token}`);
  expect(real.ok()).toBeTruthy();
  expect(await real.json()).toEqual({ receipt_id: receiptId, processing_status: "received" });
  await expect(help.getByRole("status").filter({ hasText: "Photos received" })).toHaveText("Photos received");

  const reviewing = help.getByRole("status").filter({ hasText: "Reviewing your photos" });
  fixtureStatus = "reviewing";
  await expect(reviewing).toHaveText("Reviewing your photos");
  const failed = page.waitForResponse((response) => progressEndpoint.test(response.url()) && response.status() === 503);
  failNextRead = true;
  await failed;
  const recovered = page.waitForResponse((response) => progressEndpoint.test(response.url()) && response.ok());
  await expect(reviewing).toBeVisible();
  expect(await (await recovered).json()).toEqual({ receipt_id: receiptId, processing_status: "reviewing" });
  await expect(reviewing).toBeVisible();
  expect(posts).toBe(1);

  const restored = page.waitForResponse((response) => response.url() === uploadUrl && response.request().method() === "GET");
  await page.reload();
  expect((await (await restored).json()).receipt_id).toBe(receiptId);
  await expect(reviewing).toBeVisible();
  fixtureStatus = "review_complete";
  await expect(help.getByRole("status").filter({ hasText: "Photo review complete" })).toHaveText("Photo review complete");
  await expectProgressPollingStopped(page);
  expect(posts).toBe(1);
  await expectReceiptCount(page.request, claimId, 1);
});

test("Mira's active receipt ignores a delayed status response for the previous receipt", async ({ page }) => {
  const help = await openD07(page);
  let previousUrl;
  let previousReads = 0;
  let releasePrevious;
  let finishPrevious;
  const holdPrevious = new Promise((resolve) => { releasePrevious = resolve; });
  const previousFinished = new Promise((resolve) => { finishPrevious = resolve; });
  await page.route(progressEndpoint, async (route) => {
    const currentUrl = route.request().url();
    previousUrl ??= currentUrl;
    const [, , receiptId] = currentUrl.match(progressEndpoint);
    if (currentUrl === previousUrl) {
      previousReads += 1;
      try {
        await holdPrevious;
        await route.fulfill({ json: {
          receipt_id: receiptId, processing_status: "review_complete", specialist_review_requested: true,
        } });
      } catch {
        // The previous receipt's request can be canceled as soon as the claim changes.
      } finally {
        finishPrevious();
      }
      return;
    }
    return route.fulfill({ json: { receipt_id: receiptId, processing_status: "reviewing" } });
  });

  try {
    const previousRequest = page.waitForRequest(progressEndpoint);
    const previous = await submitFixturePhoto(page, help);
    const [, previousClaim, previousReceipt] = (await previousRequest).url().match(progressEndpoint);
    expect(previousReceipt).toBe(previous.receiptId);
    await expect(help.getByText("Photos received", { exact: true })).toBeVisible();
    await selectD07Evidence(page);
    const activeResponse = page.waitForResponse((response) => progressEndpoint.test(response.url()) && response.url() !== previousUrl);
    const active = await submitFixturePhoto(page, help);
    const [, activeClaim, activeReceipt] = (await activeResponse).url().match(progressEndpoint);
    expect(activeClaim).not.toBe(previousClaim);
    expect(activeReceipt).toBe(active.receiptId);
    expect(activeReceipt).not.toBe(previousReceipt);
    await expect(help.getByText("Reviewing your photos", { exact: true })).toBeVisible();
    releasePrevious();
    await previousFinished;
    await expect(help.getByText("Reviewing your photos", { exact: true })).toBeVisible();
    await expect(help.getByText("Photo review complete", { exact: true })).toHaveCount(0);
    await expect(help.getByText("Specialist review requested", { exact: true })).toHaveCount(0);
    expect(previousReads).toBe(1);
  } finally {
    releasePrevious();
  }
});

test("Mira's progress stops polling after authorization is lost", async ({ page }) => {
  const help = await openD07(page);
  let reads = 0;
  await page.route(progressEndpoint, (route) => {
    if (++reads > 1) return route.fulfill({ status: 401 });
    const [, , receiptId] = route.request().url().match(progressEndpoint);
    return route.fulfill({ json: { receipt_id: receiptId, processing_status: "reviewing" } });
  });
  const unauthorized = page.waitForResponse((response) => progressEndpoint.test(response.url()) && response.status() === 401);
  await submitFixturePhoto(page, help);
  await expect(help.getByText("Reviewing your photos", { exact: true })).toBeVisible();
  await unauthorized;
  await expectProgressPollingStopped(page);
  await expect(help.getByText("Reviewing your photos", { exact: true })).toBeVisible();
  expect(reads).toBe(2);
});

async function prepareStaffEvidence(request, receiptId, complete = false) {
  const response = await request.post(`${backend}/api/test/e2e/staff-evidence/${receiptId}`, { params: { complete } });
  expect(response.ok(), `Staff evidence fixture failed: ${await response.text()}`).toBeTruthy();
  return response.json();
}

async function staffPage(context) {
  const staff = await context.newPage();
  const login = await staff.request.post(`${backend}/api/v1/auth/agent/dev-login`);
  expect(login.ok()).toBeTruthy();
  const { access_token } = await login.json();
  await staff.addInitScript((token) => {
    localStorage.setItem("intellisupport_staff_app_jwt", token);
    localStorage.setItem("intellisupport_staff_role", "agent");
  }, access_token);
  return { staff, token: access_token };
}

async function openDeliveryDispute(page) {
  const fixture = await page.request.post(`${backend}/api/test/e2e/delivery-order`);
  expect(fixture.ok(), await fixture.text()).toBeTruthy();
  const { order_id: orderId } = await fixture.json();
  await startChat(page, { id: 3, name: "Mira", email: "demo03@example.test" });
  const help = page.getByRole("region", { name: "Order help" });
  await page.getByRole("button", { name: "Help with an order" }).click();
  await help.getByRole("button", { name: `Order #${orderId} · delivered` }).click();
  await help.getByRole("button", { name: "Marked delivered but not received" }).click();
  await expect(help.getByRole("status")).toHaveText("Support can investigate the recorded delivery. You don’t need to send photos.");
  await expect(help.getByRole("button", { name: "Upload photos" })).toHaveCount(0);
  return { help, orderId };
}

async function deliveryTickets(request, token, orderId) {
  const response = await request.get(`${backend}/api/v1/tickets`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(response.ok()).toBeTruthy();
  return (await response.json()).filter((row) => row.order_id === orderId);
}

test("Mira requests a delivery investigation, restores it, and closes its staff ticket when the parcel arrives",
  async ({ page, context }) => {
    let investigateFrames = 0;
    await page.routeWebSocket(/\/ws\/chat(?:\?|\/)/, (socket) => {
      const server = socket.connectToServer();
      socket.onMessage((message) => {
        server.send(message);
        if (JSON.parse(message).action?.outcome === "investigation") {
          investigateFrames += 1;
          // Simulate the same explicit request arriving twice.
          server.send(message);
        }
      });
    });
    const { help, orderId } = await openDeliveryDispute(page);
    await help.getByRole("button", { name: "Request delivery investigation" }).click();
    await expect(help.getByRole("status")).toHaveText("Delivery investigation requested. Support will check the recorded delivery.");
    expect(investigateFrames).toBe(1);
    await expect(help.getByRole("button", { name: "Request delivery investigation" })).toHaveCount(0);
    await page.reload();
    await expect(help.getByRole("status")).toHaveText("Delivery investigation requested. Support will check the recorded delivery.");
    await expect(page.getByRole("banner")).not.toContainText("joined the chat");

    const { staff, token } = await staffPage(context);
    const tickets = await deliveryTickets(page.request, token, orderId);
    expect(tickets).toHaveLength(1);
    const [ticket] = tickets;
    expect(ticket).toMatchObject({ status: "escalated", subject: "Delivery investigation" });
    const searchTicket = async () => {
      await staff.getByPlaceholder("Ticket #").fill(String(ticket.id));
      await staff.getByRole("button", { name: "Search", exact: true }).click();
      await expect(staff.getByRole("heading", { name: `Ticket #${ticket.id}`, exact: true })).toBeVisible();
    };
    await staff.goto("/agent/tickets");
    await searchTicket();
    await expect(staff.getByText("The customer reports a missing parcel for an order marked delivered.")).toBeVisible();

    await help.getByRole("button", { name: "I received it" }).click();
    await expect(help.getByRole("status")).toHaveText("Thanks for confirming that your parcel arrived. This delivery claim is closed.");
    await page.reload();
    await expect(help.getByRole("status")).toHaveText("Thanks for confirming that your parcel arrived. This delivery claim is closed.");
    await expect(help.getByRole("button", { name: "I received it" })).toHaveCount(0);
    await searchTicket();
    await expect(staff.getByText(/The customer confirmed the parcel arrived\./)).toBeVisible();
    const closed = await deliveryTickets(page.request, token, orderId);
    expect(closed).toHaveLength(1);
    expect(closed[0]).toMatchObject({ id: ticket.id, status: "closed" });
  });

test("a delayed investigation from another tab cannot reopen Mira’s self-resolved delivery claim",
  async ({ page, context }) => {
    let sendHeldRequest;
    let onHold;
    const held = new Promise((resolve) => { onHold = resolve; });
    await page.routeWebSocket(/\/ws\/chat(?:\?|\/)/, (socket) => {
      const server = socket.connectToServer();
      socket.onMessage((message) => {
        if (JSON.parse(message).action?.outcome === "investigation") {
          sendHeldRequest = () => server.send(message);
          onHold();
        } else {
          server.send(message);
        }
      });
    });
    const { help, orderId } = await openDeliveryDispute(page);
    const otherTab = await context.newPage();
    await otherTab.goto("/chat");
    const otherHelp = otherTab.getByRole("region", { name: "Order help" });
    await expect(otherHelp.getByRole("button", { name: "I received it" })).toBeEnabled();
    await help.getByRole("button", { name: "Request delivery investigation" }).click();
    await held;
    await otherHelp.getByRole("button", { name: "I received it" }).click();
    await expect(otherHelp.getByRole("status")).toContainText("This delivery claim is closed.");
    sendHeldRequest();
    await expect(help.getByRole("status")).toContainText("This delivery claim is closed.");
    await page.reload();
    await expect(help.getByRole("status")).toContainText("This delivery claim is closed.");
    const { token } = await staffPage(context);
    expect(await deliveryTickets(page.request, token, orderId)).toEqual([]);
  });

test("delivery dispute rejects a different account and shows delivery-delay guidance if the order is now in transit",
  async ({ page, browser }) => {
    let miraClaimId;
    page.on("websocket", (socket) => {
      if (!/\/ws\/chat(?:\?|\/)/.test(socket.url())) return;
      socket.on("framereceived", ({ payload }) => {
        const reply = JSON.parse(payload);
        if (reply.type === "order_triage" && reply.state?.issue === "delivery_dispute") {
          miraClaimId = reply.state.claim_id;
        }
      });
    });
    const { help, orderId } = await openDeliveryDispute(page);
    expect(miraClaimId).toBeTruthy();
    const otherContext = await browser.newContext();
    try {
      const otherPage = await otherContext.newPage();
      await otherPage.routeWebSocket(/\/ws\/chat(?:\?|\/)/, (socket) => {
        const server = socket.connectToServer();
        socket.onMessage((message) => {
          const request = JSON.parse(message);
          if (request.action?.kind === "resolve_delivery_dispute") {
            request.action.claim_id = miraClaimId;
            server.send(JSON.stringify(request));
          } else {
            server.send(message);
          }
        });
      });
      await startChat(otherPage, { id: 8, name: "Ravi", email: "demo08@example.test" });
      const otherHelp = otherPage.getByRole("region", { name: "Order help" });
      await otherPage.getByRole("button", { name: "Help with an order" }).click();
      await otherHelp.getByRole("button", { name: /^Order #19 · delivered\b/ }).click();
      await otherHelp.getByRole("button", { name: "Marked delivered but not received" }).click();
      await otherHelp.getByRole("button", { name: "Request delivery investigation" }).click();
      await expect(otherHelp.getByRole("alert")).toContainText("This delivery claim is unavailable.");
    } finally {
      await otherContext.close();
    }

    const changed = await page.request.post(`${backend}/api/test/e2e/delivery-order/${orderId}/in-transit`);
    expect(changed.ok(), await changed.text()).toBeTruthy();
    await help.getByRole("button", { name: "Request delivery investigation" }).click();
    await expect(help.getByRole("alert")).toContainText("The order is no longer marked delivered.");
    await expect(help.getByRole("status")).toContainText("Your parcel is still in transit.");
    await expect(help.getByRole("button", { name: "Request delivery investigation" })).toHaveCount(0);
    await page.getByRole("button", { name: "Help with an order" }).click();
    await help.getByRole("button", { name: `Order #${orderId} · shipped` }).click();
    await help.getByRole("button", { name: "Delivery delay" }).click();
    await expect(help.getByRole("status")).toContainText("Check tracking in Order help");
    const login = await page.request.post(`${backend}/api/v1/auth/agent/dev-login`);
    expect(login.ok()).toBeTruthy();
    expect(await deliveryTickets(page.request, (await login.json()).access_token, orderId)).toEqual([]);
  });

async function finishEvidenceReview(request, receiptId, outcome) {
  const response = await request.post(`${backend}/api/test/e2e/staff-evidence/${receiptId}`, {
    params: { routing_outcome: outcome },
  });
  expect(response.ok(), `Evidence routing fixture failed: ${await response.text()}`).toBeTruthy();
  return response.json();
}

function waitForCompletedReview(page, receiptId) {
  return page.waitForResponse(async (response) => {
    if (!response.ok() || response.url().match(progressEndpoint)?.[2] !== receiptId) return false;
    return (await response.json()).processing_status === "review_complete";
  });
}

test("Mira's specialist request is restored and only a real takeover announces the named agent", async ({ page, context }) => {
  const help = await openD07(page);
  const { receiptId, uploadUrl } = await submitFixturePhoto(page, help);
  const queued = help.getByRole("status").filter({ hasText: /^Specialist review requested$/ });
  const connection = page.getByRole("banner").getByRole("status");
  const completed = waitForCompletedReview(page, receiptId);
  const handoff = await finishEvidenceReview(page.request, receiptId, "specialist");
  expect(handoff).toMatchObject({ handoff_count: 1, takeover_status: "NONE" });
  expect(handoff.ticket_id).toBeGreaterThan(0);
  const expected = {
    receipt_id: receiptId, processing_status: "review_complete", specialist_review_requested: true,
  };
  expect(await (await completed).json()).toEqual(expected);
  await expect(queued).toBeVisible();
  await expect(connection).toHaveText("Online — typically replies instantly");

  const restored = waitForCompletedReview(page, receiptId);
  await page.reload();
  expect(await (await restored).json()).toEqual(expected);
  await expect(queued).toBeVisible();
  await expect(connection).toHaveText("Online — typically replies instantly");
  await expectProgressPollingStopped(page);

  const { staff } = await staffPage(context);
  await staff.routeWebSocket(/\/ws\/agent\//, (socket) => {
    const server = socket.connectToServer();
    socket.onMessage((message) => {
      const payload = JSON.parse(message);
      // Supply a distinctive staff display name while using the real takeover RPC and event.
      server.send(payload.type === "takeover" ? JSON.stringify({ ...payload, agent_name: "Priya" }) : message);
    });
  });
  await staff.goto("/agent/sessions");
  await staff.getByRole("button", { name: new RegExp(handoff.session_id.slice(0, 8)) }).click();
  await expect(staff.getByText("AI assistant is replying")).toBeVisible();
  await expect(connection).not.toContainText("joined the chat");
  await staff.getByRole("button", { name: "Take over chat" }).click();
  await expect(connection).toHaveText("Priya joined the chat");
  await expect(queued).toBeVisible();
  await expect(help).not.toContainText(/NEEDS_REVIEW|FLAGGED|risk_score|verification_status/);

  const stored = await page.request.get(`${backend}/api/test/e2e/evidence-handoff/${receiptId}`);
  expect(stored.ok()).toBeTruthy();
  expect(await stored.json()).toEqual({ ...handoff, takeover_status: "ACTIVE" });
  await expectReceiptCount(page.request, uploadUrl.match(photoEndpoint)[1], 1);
  await page.getByRole("button", { name: "End Chat" }).click();
  await expect(queued).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Sign in for support" })).toBeVisible();
  await expect(connection).toHaveCount(0);
});

test("a verified D07 receipt shows completion with no specialist request", async ({ page }) => {
  const help = await openD07(page);
  const { receiptId } = await submitFixturePhoto(page, help);
  const completed = waitForCompletedReview(page, receiptId);
  const handoff = await finishEvidenceReview(page.request, receiptId, "verified");
  expect(handoff).toMatchObject({ ticket_id: null, handoff_count: 0, takeover_status: "NONE" });
  expect(await (await completed).json()).toEqual({ receipt_id: receiptId, processing_status: "review_complete" });
  await expect(help.getByRole("status").filter({ hasText: /^Photo review complete$/ })).toBeVisible();
  await expect(help.getByText("Specialist review requested", { exact: true })).toHaveCount(0);
});

test("Mira's live ticket shows D07 photo evidence without entering a receipt ID", async ({ page, context }) => {
  const help = await openD07(page);
  const { receiptId } = await submitFixturePhoto(page, help);
  const { ticket_id, session_id, empty_ticket_id } = await prepareStaffEvidence(page.request, receiptId);
  const { staff, token } = await staffPage(context);
  const customerToken = await page.evaluate(() => localStorage.getItem("intellisupport_customer_app_jwt"));
  const listPath = `/api/v1/tickets/${ticket_id}/photo-receipts`;
  const wrongPath = `/api/v1/tickets/${empty_ticket_id}/photo-receipts/${receiptId}`;
  const thumbnailSuffix = "/photos/1/thumbnail";

  await staff.goto("/agent/sessions");
  await staff.getByRole("button", { name: new RegExp(session_id.slice(0, 8)) }).click();
  await staff.getByText("Ticket evidence", { exact: true }).click();
  await expect(staff.getByText(`Ticket #${ticket_id}`, { exact: true })).toBeVisible();
  const panel = staff.getByRole("region", { name: "Claim evidence" });
  await expect(panel.getByText("Some checks are pending.")).toBeVisible();
  await prepareStaffEvidence(page.request, receiptId, true);
  await panel.getByRole("button", { name: "Refresh evidence" }).click();
  await expect(panel.getByText("Needs review", { exact: true })).toBeVisible();
  await expect(panel.getByText(/Review priority\s*0\s*\/ 100/)).toBeVisible();
  await expect(panel.getByText(/supports the BassBuds TWS model.*missing the claimed ear tips/)).toBeVisible();
  await panel.getByText("Vision findings", { exact: true }).click();
  await expect(panel.getByText("Photo 1 shows the BassBuds TWS label.")).toBeVisible();
  const thumbnail = staff.waitForResponse((response) => response.url().includes(listPath)
    && response.url().endsWith(thumbnailSuffix));
  await panel.locator("summary").filter({ hasText: /^Photo 1$/ }).click();
  expect((await thumbnail).headers()["cache-control"]).toBe("private, no-store");
  const image = panel.getByRole("img", { name: "Photo 1 thumbnail" });
  await expect(image).toBeVisible();
  await expect.poll(() => image.evaluate((node) => node.naturalWidth)).toBe(480);

  for (const path of [listPath, `${listPath}/${receiptId}/report`, `${listPath}/${receiptId}${thumbnailSuffix}`]) {
    const denied = await staff.request.get(backend + path, { headers: { Authorization: `Bearer ${customerToken}` } });
    expect(denied.status()).toBe(401);
  }
  for (const suffix of ["/report", thumbnailSuffix]) {
    const wrong = await staff.request.get(backend + wrongPath + suffix, { headers: { Authorization: `Bearer ${token}` } });
    expect(wrong.status()).toBe(404);
  }
});

test("staff can review earlier submissions, retry a failed report, and switch tickets during a slow read", async ({ page, context }) => {
  const help = await openD07(page);
  const { receiptId, uploadUrl } = await submitFixturePhoto(page, help);
  const customerToken = await page.evaluate(() => localStorage.getItem("intellisupport_customer_app_jwt"));
  const extra = await page.request.post(uploadUrl, {
    headers: { Authorization: `Bearer ${customerToken}`, "Idempotency-Key": crypto.randomUUID() },
    multipart: { photos: await fixturePhoto(page) },
  });
  expect(extra.ok(), await extra.text()).toBeTruthy();
  const latest = (await extra.json()).receipt_id;
  const { ticket_id } = await prepareStaffEvidence(page.request, latest, true);
  await prepareStaffEvidence(page.request, receiptId, true);
  const { staff } = await staffPage(context);
  const earlierReport = `**/tickets/${ticket_id}/photo-receipts/${receiptId}/report`;
  await staff.route(earlierReport, (route) => route.fulfill({ status: 503 }), { times: 1 });
  await staff.goto("/agent/tickets");
  await staff.getByRole("button", { name: "Ear tips missing" }).click();
  const panel = staff.getByRole("region", { name: "Claim evidence" });
  const submissions = panel.getByLabel("Photo submission");
  await expect(submissions).toHaveValue(latest);
  await submissions.selectOption(receiptId);
  await expect(panel.getByRole("alert")).toHaveText("Could not load the evidence report. Refresh evidence to retry.");
  await panel.getByRole("button", { name: "Refresh evidence" }).click();
  await expect(submissions).toHaveValue(receiptId);
  await expect(panel.getByText("Needs review", { exact: true })).toBeVisible();

  let release;
  let signalHeld;
  let signalFinished;
  const gate = new Promise((resolve) => { release = resolve; });
  const held = new Promise((resolve) => { signalHeld = resolve; });
  const finished = new Promise((resolve) => { signalFinished = resolve; });
  await staff.route(earlierReport, async (route) => {
    try {
      const real = await route.fetch();
      signalHeld();
      await gate;
      await route.fulfill({ response: real });
    } catch {
      // Switching tickets aborts the old browser request.
    } finally {
      signalFinished();
    }
  }, { times: 1 });
  try {
    await panel.getByRole("button", { name: "Refresh evidence" }).click();
    await held;
    await staff.getByRole("button", { name: "Tracking a dispatched phone" }).click();
    await expect(panel.getByText("No photos have been submitted for this ticket.")).toBeVisible();
    release();
    await finished;
    await expect(panel.getByText("No photos have been submitted for this ticket.")).toBeVisible();
    await expect(panel.locator("summary").filter({ hasText: /^Photo 1$/ })).toHaveCount(0);
    await expect(panel.getByText(/BassBuds/)).toHaveCount(0);
  } finally {
    release();
  }
});

for (const failLookup of [false, true]) {
  test(`staff refresh discovers a D07 ticket linked after opening Live Sessions (${failLookup ? "failed lookup" : "no ticket"})`, async ({ page, context }) => {
    const help = await openD07(page);
    const { receiptId } = await submitFixturePhoto(page, help);
    const { staff, token } = await staffPage(context);
    const sessions = await staff.request.get(`${backend}/api/v1/dashboard/sessions`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(sessions.ok()).toBeTruthy();
    const miraSessions = (await sessions.json()).active_sessions.filter((session) => session.customer_id === 3);
    expect(miraSessions).toHaveLength(1);
    const { session_id } = miraSessions[0];
    const ticketLookup = `**/api/v1/dashboard/sessions/${session_id}/ticket`;
    if (failLookup) {
      await staff.route(ticketLookup, (route) => route.fulfill({ status: 503 }), { times: 1 });
    }

    await staff.goto("/agent/sessions");
    await staff.getByRole("button", { name: new RegExp(session_id.slice(0, 8)) }).click();
    await staff.getByText("Ticket evidence", { exact: true }).click();
    const panel = staff.getByRole("region", { name: "Claim evidence" });
    const refresh = panel.getByRole("button", { name: "Refresh evidence" });
    if (failLookup) {
      await expect(panel.getByRole("alert")).toHaveText("Could not load the linked ticket. Refresh evidence to retry.");
    } else {
      await expect(panel.getByText("No ticket is linked to this session.")).toBeVisible();
    }
    await expect(refresh).toBeEnabled();
    await expect(panel.getByLabel("Photo submission")).toHaveCount(0);

    const { ticket_id, empty_ticket_id } = await prepareStaffEvidence(page.request, receiptId, true);
    await refresh.click();
    await expect(panel.getByText(`Ticket #${ticket_id}`, { exact: true })).toBeVisible();
    await expect(panel.getByLabel("Photo submission")).toHaveValue(receiptId);
    await expect(panel.getByText("Needs review", { exact: true })).toBeVisible();
    await expect(panel.getByText(/supports the BassBuds TWS model.*missing the claimed ear tips/)).toBeVisible();
    await expect(panel.getByRole("alert")).toHaveCount(0);

    // Simulate a changed session link. The next ticket's receipt list still comes from the backend.
    await staff.route(ticketLookup, (route) => route.fulfill({ json: { ticket_id: empty_ticket_id } }), { times: 1 });
    await refresh.click();
    await expect(panel.getByText(`Ticket #${empty_ticket_id}`, { exact: true })).toBeVisible();
    await expect(panel.getByText("No photos have been submitted for this ticket.")).toBeVisible();
    await expect(panel.getByLabel("Photo submission")).toHaveCount(0);
    await expect(panel.getByText(/BassBuds|ear tips/)).toHaveCount(0);
  });
}
