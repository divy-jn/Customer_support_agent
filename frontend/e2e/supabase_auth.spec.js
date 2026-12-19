import { expect, test } from "@playwright/test";

const email = "gina@example.test";
const password = "test-only-password";
const customer = { id: 17, name: "Gina", email, role: "customer" };

function appToken(subject) {
  const claims = Buffer.from(JSON.stringify({ sub: String(subject), exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url");
  return `test.${claims}.test`;
}

async function mockSignIn(page, principal, portal) {
  const token = appToken(principal.id ?? principal.role);
  const authCalls = [];
  await page.route("https://auth.example.test/auth/v1/token?grant_type=password", async (route) => {
    authCalls.push(route.request().postDataJSON());
    expect(route.request().headers().apikey).toBe("sb_publishable_example_test");
    await route.fulfill({ json: { access_token: "supabase-test-token" } });
  });
  await page.route("**/api/auth/supabase/exchange", async (route) => {
    expect(route.request().headers().authorization).toBe("Bearer supabase-test-token");
    expect(route.request().postDataJSON()).toEqual({ portal });
    await route.fulfill({ json: { access_token: token, principal } });
  });
  return { token, authCalls };
}

async function submitSignIn(page) {
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
}

test("customer signs in, retries a failed history request, and returns to chat", async ({ page, isMobile }) => {
  const { token, authCalls } = await mockSignIn(page, customer, "customer");
  const socketTokens = [];
  await page.routeWebSocket(/\/ws\/chat(?:\?|\/)/, (socket) => {
    socketTokens.push(new URL(socket.url()).searchParams.get("token"));
  });
  let historyAttempts = 0;
  await page.route("**/api/v1/customers/17/history", async (route) => {
    expect(route.request().headers().authorization).toBe(`Bearer ${token}`);
    historyAttempts++;
    if (historyAttempts === 1) {
      await route.fulfill({ status: 403, json: { detail: "Access denied" } });
    } else {
      await route.fulfill({ json: { recent_orders: [], recent_tickets: [] } });
    }
  });
  await page.goto("/support");
  await expect(page.getByLabel("Password", { exact: true })).toBeVisible();
  expect(authCalls).toEqual([]);
  expect(socketTokens).toEqual([]);

  await submitSignIn(page);
  await expect(page.locator("header").getByText("Online")).toBeVisible();
  expect(authCalls).toEqual([{ email, password }]);
  expect(socketTokens).toEqual([token]);
  const historyButton = page.getByRole("button", { name: "View history for Gina" });
  await historyButton.click();
  const history = page.getByRole("dialog", { name: "Support history" });
  await expect(history).toBeVisible();
  if (isMobile) expect(await history.evaluate((element) => element.matches(":modal"))).toBe(true);
  const historyError = page.getByRole("alert").filter({ hasText: "Could not load your history (403)." });
  await expect(historyError).toBeVisible();
  await expect(historyError).toBeInViewport({ ratio: 1 });
  await history.getByRole("button", { name: "Retry history" }).click();
  await expect(history.getByText("No recent tickets.")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(history).toBeHidden();
  await expect(historyButton).toBeFocused();
});

test("switching customers in another tab clears the previous profile, transcript, and draft", async ({ page, context }) => {
  const { token } = await mockSignIn(page, customer, "customer");
  const nextToken = appToken(18);
  const connections = [];
  await page.routeWebSocket(/\/ws\/chat(?:\?|\/)/, (socket) => {
    const url = new URL(socket.url());
    connections.push(url);
    if (url.searchParams.get("token") === token) {
      socket.send(JSON.stringify({
        type: "system",
        session_id: "first-customer-session",
        history: [{ role: "agent", content: "First customer’s support message" }],
      }));
    }
  });

  await page.goto("/support");
  await submitSignIn(page);
  await expect(page.getByText("First customer’s support message")).toBeVisible();
  const composer = page.getByRole("textbox", { name: "Your message" });
  await composer.fill("First customer’s draft");

  const otherTab = await context.newPage();
  await otherTab.goto("/reset-password");
  await otherTab.evaluate((replacementToken) => {
    localStorage.setItem("intellisupport_customer_app_jwt", replacementToken);
  }, nextToken);

  await expect.poll(() => connections.at(-1)?.searchParams.get("token")).toBe(nextToken);
  expect(connections.at(-1).pathname).toBe("/ws/chat");
  await expect(page.getByText("First customer’s support message")).toHaveCount(0);
  await expect(composer).toHaveValue("");
  await expect(page.getByRole("button", { name: "View history for Gina" })).toHaveCount(0);

  await otherTab.evaluate(() => localStorage.removeItem("intellisupport_customer_app_jwt"));
  await expect(page.getByRole("heading", { name: "Sign in for support" })).toBeVisible();
  await expect(composer).toHaveCount(0);
});

test("staff authenticates directory, search and history and sees the admin role boundary", async ({ page }) => {
  const { token } = await mockSignIn(page, { role: "agent", email }, "staff");
  const paths = [];
  await page.route("**/api/v1/customers**", async (route) => {
    expect(route.request().headers().authorization).toBe(`Bearer ${token}`);
    const url = new URL(route.request().url());
    paths.push(url.pathname);
    if (url.pathname.endsWith("/history")) {
      await route.fulfill({ status: 503, json: { detail: "Unavailable" } });
    } else {
      await route.fulfill({ json: [customer] });
    }
  });
  await page.goto("/agent/customers");
  await expect(page.getByRole("heading", { name: "Staff sign-in" })).toBeVisible();
  expect(paths).toEqual([]);
  await submitSignIn(page);
  const customerEntry = page.getByRole("button", { name: /Gina/ });
  await expect(customerEntry).toBeVisible();
  await page.getByPlaceholder("Search name or email...").fill("Gina");
  await expect.poll(() => paths.includes("/api/v1/customers/search")).toBe(true);
  await customerEntry.click();
  const historyError = page.getByRole("alert").filter({ hasText: "Could not load customer history (503)." });
  await expect(historyError).toBeVisible();
  await historyError.scrollIntoViewIfNeeded();
  await expect(historyError).toBeInViewport({ ratio: 1 });
  expect(paths).toEqual(expect.arrayContaining(["/api/v1/customers", "/api/v1/customers/17/history"]));
  await page.goto("/admin/settings");
  await expect(page.getByRole("alert").filter({ hasText: "403" })).toBeVisible();
});


test("admin loads and filters authenticated activity logs", async ({ page }) => {
  const { token } = await mockSignIn(page, { role: "admin", email }, "staff");
  const requests = [];
  await page.route("**/api/v1/admin/logs?**", async (route) => {
    expect(route.request().headers().authorization).toBe(`Bearer ${token}`);
    const url = new URL(route.request().url());
    requests.push(Object.fromEntries(url.searchParams));
    const logs = url.searchParams.has("search") ? [] : [{
      timestamp: "2026-11-28T03:00:00Z", level: "INFO",
      logger: "tracking", message: "workflow_turn", trace_id: "synthetic-trace",
    }];
    await route.fulfill({ json: { logs, total: logs.length } });
  });

  await page.goto("/admin/logs");
  await expect(page.getByRole("heading", { name: "Administrator sign-in" })).toBeVisible();
  expect(requests).toEqual([]);
  await submitSignIn(page);
  const logEntry = page.getByRole("table").getByRole("cell", { name: "workflow_turn", exact: true });
  await expect(logEntry).toBeVisible();
  await logEntry.scrollIntoViewIfNeeded();
  await expect(logEntry).toBeInViewport();
  await page.getByLabel("Level", { exact: true }).selectOption("WARNING");
  await page.getByLabel("Search logs").fill("missing");
  await page.getByRole("button", { name: "Apply filters" }).click();
  await expect(page.getByText("No matching log entries.")).toBeVisible();
  expect(requests.at(-1)).toEqual({ limit: "100", level: "WARNING", search: "missing" });
});

test("agent dashboard uses the existing test administrator login", async ({ page }) => {
  const token = appToken("admin");
  await page.route("**/api/auth/test-login/admin", async (route) => {
    expect(route.request().method()).toBe("POST");
    expect(route.request().postData()).toBeNull();
    await route.fulfill({ json: { access_token: token, principal: { role: "admin" } } });
  });
  await page.route("**/api/v1/dashboard/**", (route) => route.fulfill({ status: 503 }));
  await page.goto("/agent");
  await expect(page.getByRole("button", { name: "Log in as test administrator" })).toHaveCount(0);
  await page.getByRole("button", { name: "Open agent dashboard as test administrator" }).click();
  await expect(page.getByRole("heading", { name: "Support overview" })).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem("intellisupport_staff_role"))).toBe("admin");
});
