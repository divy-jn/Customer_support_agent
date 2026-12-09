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
