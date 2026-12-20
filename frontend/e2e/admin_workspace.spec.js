import { expect, test } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  const claims = Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url");
  await page.addInitScript((token) => {
    localStorage.setItem("intellisupport_staff_app_jwt", token);
    localStorage.setItem("intellisupport_staff_role", "admin");
  }, `test.${claims}.test`);
});

test("the model cannot be edited until settings load and only a changed ID is saved", async ({ page }) => {
  const original = { model: "deepseek.v3.2", provider: "bedrock", available_models: ["deepseek.v3.2", "next-model"] };
  let failLoad = true;
  const writes = [];

  await page.route("**/api/v1/admin/system-info", (route) => route.fulfill({ json: { app_version: "2.0.0" } }));
  await page.route("**/api/v1/admin/metrics", (route) => route.fulfill({ json: {} }));
  await page.route("**/api/v1/admin/llm-settings", async (route) => {
    if (route.request().method() === "POST") {
      const update = route.request().postDataJSON();
      writes.push(update);
      await route.fulfill({ json: { status: "success", settings: { model: update.model, provider: "bedrock" } } });
    } else {
      await route.fulfill(failLoad ? { status: 503, json: {} } : { json: original });
    }
  });

  await page.goto("/admin/settings");
  const modelSection = page.getByRole("region", { name: "AI Model" });
  await expect(modelSection.getByRole("alert")).toHaveText("Could not load the current model settings.");
  await expect(modelSection.getByRole("button", { name: "Save changes" })).toHaveCount(0);
  expect(writes).toEqual([]);

  failLoad = false;
  await modelSection.getByRole("button", { name: "Retry" }).click();
  const field = modelSection.getByLabel("Model ID");
  const save = modelSection.getByRole("button", { name: "Save changes" });
  await expect(field).toHaveValue(original.model);
  await expect(save).toBeDisabled();
  await field.fill("   ");
  await expect(save).toBeDisabled();
  await field.fill(" next-model ");
  await expect(save).toBeEnabled();
  await save.click();
  await expect(modelSection.getByRole("status")).toContainText("Model saved.");
  await expect(field).toHaveValue("next-model");
  await expect(save).toBeDisabled();
  expect(writes).toEqual([{ model: "next-model" }]);
});

test("failed health requests leave healthy panels useful and preserve a stale result explicitly", async ({ page }) => {
  let failHealth = false;
  await page.route("**/api/v1/admin/health", (route) => route.fulfill(failHealth ? { status: 503, json: {} } : {
    json: { overall: "degraded", services: { llm: { status: "configured", provider: "bedrock", model: "deepseek.v3.2" } } },
  }));
  await page.route("**/api/v1/admin/connections", (route) => route.fulfill({
    json: { active_customer_sessions: 0, active_agent_sessions: 2 },
  }));
  await page.route("**/api/v1/admin/metrics", (route) => route.fulfill({ status: 503, json: {} }));
  await page.route("**/api/v1/admin/workers", (route) => route.fulfill({ status: 503, json: {} }));

  await page.goto("/admin");
  const services = page.getByRole("region", { name: "Services" });
  await expect(services.getByText("Configured", { exact: true })).toBeVisible();
  await expect(page.getByRole("region", { name: "Performance since startup" }).getByRole("alert")).toContainText("Could not load");
  const connections = page.getByRole("region", { name: "Live connections" });
  await expect(connections.getByText("0", { exact: true })).toBeVisible();
  await expect(connections.getByText("2", { exact: true })).toBeVisible();

  failHealth = true;
  await services.getByRole("button", { name: "Refresh services" }).click();
  await expect(services.getByRole("alert")).toContainText("Showing the last successful result");
  await expect(services.getByText("Configured", { exact: true })).toBeVisible();
});

test("late knowledge previews cannot overwrite the currently selected document", async ({ page }) => {
  let finishFirst;
  const firstResponse = new Promise((resolve) => { finishFirst = resolve; });
  const directory = ["slow.md", "next.md"].map((filename) => ({
    filename, size_bytes: 512, modified_at: "2026-11-28T03:00:00Z",
  }));
  await page.route("**/api/v1/admin/knowledge-base", (route) => route.fulfill({ json: { documents: directory } }));
  await page.route("**/api/v1/admin/knowledge-base/slow.md", async (route) => {
    await firstResponse;
    await route.fulfill({ json: { content: "This preview is obsolete." } });
  });
  await page.route("**/api/v1/admin/knowledge-base/next.md", (route) => route.fulfill({
    json: { content: "This preview belongs to the active document." },
  }));

  await page.goto("/admin/knowledge");
  const firstRequest = page.waitForRequest("**/api/v1/admin/knowledge-base/slow.md");
  await page.getByRole("button", { name: /slow.md/ }).click();
  await firstRequest;
  const back = page.getByRole("button", { name: "Back to documents" });
  try {
    if (await back.isVisible()) {
      await expect(page.getByRole("heading", { name: "slow.md" })).toBeFocused();
      await back.click();
      await expect(page.getByRole("button", { name: /slow.md/ })).toBeFocused();
    }
    await page.getByRole("button", { name: /next.md/ }).click();
    await expect(page.getByText("This preview belongs to the active document.")).toBeVisible();
  } finally {
    finishFirst();
  }
  await expect(page.getByRole("heading", { name: "next.md" })).toBeVisible();
  await expect(page.getByText("This preview is obsolete.")).toHaveCount(0);
});

test("worker delays, interrupted photo checks and recovery stay visible on mobile", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  for (const path of ["health", "metrics", "connections"]) {
    await page.route(`**/api/v1/admin/${path}`, (route) => route.fulfill({ json: {} }));
  }
  let state = "delayed";
  const empty = { pending: 0, deferred: 0, max_attempts: 0, overdue_seconds: 0 };
  await page.route("**/api/v1/admin/workers", (route) => {
    expect(route.request().method()).toBe("GET");
    if (state === "offline") return route.fulfill({ status: 503, json: {} });
    const ok = state === "recovered";
    return route.fulfill({ json: {
      polls: [
        { lane: "vision-1", state: ok ? "recent" : "stale", age_seconds: ok ? 1 : 250 },
        { lane: "refund", state: ok ? "recent" : "missing", age_seconds: ok ? 5 : null },
      ],
      photos: { pending: ok ? 0 : 1, routing_retries: 0, oldest_seconds: 310, expired_leases: ok ? 0 : 1, active_leases: 0, retryable_checks: ok ? 0 : 2 },
      queues: { credit: empty, refund: ok ? empty : { ...empty, pending: 2, deferred: 1, max_attempts: 3 } },
    } });
  });
  await page.goto("/admin");
  const panel = page.getByRole("region", { name: "Claim workers" });
  await expect(panel.getByText("Delayed", { exact: true })).toBeVisible();
  await expect(panel.getByText("No signal")).toBeVisible();
  await expect(panel.getByText("2 photo checks waiting to retry")).toBeVisible();
  await expect(panel.getByText(/2 pending · 1 waiting to retry/)).toBeVisible();
  await expect(panel.getByText(/Interrupted photo checks/)).toBeVisible();
  expect(await panel.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  const refresh = panel.getByRole("button", { name: "Refresh claim workers" });
  state = "offline";
  await refresh.click();
  await expect(panel.getByRole("alert")).toContainText("last successful result");
  await expect(panel.getByText("Delayed", { exact: true })).toBeVisible();
  state = "recovered";
  await refresh.click();
  await expect(panel.getByText("Recent", { exact: true })).toHaveCount(2);
  await expect(panel.getByRole("alert")).toHaveCount(0);
  await expect(panel.getByText(/Interrupted photo checks/)).toHaveCount(0);
});
