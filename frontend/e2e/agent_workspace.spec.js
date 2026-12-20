import { expect, test } from "@playwright/test";

function agentToken() {
  const payload = Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3000 })).toString("base64url");
  return `test.${payload}.test`;
}

async function signInAsAgent(page) {
  await page.route("https://auth.example.test/auth/v1/token?grant_type=password", (route) =>
    route.fulfill({ json: { access_token: "supabase-test-token" } })
  );
  await page.route("**/api/auth/supabase/exchange", (route) =>
    route.fulfill({ json: { access_token: agentToken(), principal: { role: "agent" } } })
  );
}

async function openAgentPage(page, path) {
  await signInAsAgent(page);
  await page.goto(path);
  await page.getByLabel("Email", { exact: true }).fill("agent@example.test");
  await page.getByLabel("Password", { exact: true }).fill("test-only-password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
}

test("catalog distinguishes a failed search from no matches and shows rupee prices", async ({ page }) => {
  let searchRequests = 0;
  await page.route("**/api/v1/products/search?*", (route) => {
    searchRequests++;
    const query = new URL(route.request().url()).searchParams.get("q");
    if (query === "missing") {
      return route.fulfill({ status: 400, json: { detail: "No products found matching 'missing'" } });
    }
    if (searchRequests === 2) return route.fulfill({ status: 503 });
    return route.fulfill({
      json: [{ id: 1, name: "Phone Pro", category: "electronics", price: 49999, stock: 3 }],
    });
  });

  await openAgentPage(page, "/agent/products");
  await expect(page.getByRole("heading", { name: "Find a product" })).toBeVisible();
  expect(searchRequests).toBe(0);

  const input = page.getByRole("searchbox", { name: "Product name" });
  await input.fill("missing");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(page.getByText("No products match", { exact: false })).toBeVisible();

  await input.fill("phone");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveText("Could not search the catalog. Please try again.");
  await page.getByRole("button", { name: "Retry search" }).click();
  await expect(page.getByText("₹49,999", { exact: true })).toBeVisible();
  await expect(page.getByText("3 in stock", { exact: true })).toBeVisible();
});

test("support overview keeps independent results and marks stale activity", async ({ page }) => {
  let sessionsRequests = 0;
  await page.route("**/api/v1/dashboard/stats", (route) =>
    route.fulfill({ json: { total_tickets: 6, open_tickets: 2 } })
  );
  await page.route("**/api/v1/dashboard/sessions", (route) => {
    sessionsRequests++;
    if (sessionsRequests !== 2) return route.fulfill({ status: 503 });
    return route.fulfill({
      json: { active_sessions: [{ session_id: "abc-def", last_message: "Order needs help", message_count: 1 }] },
    });
  });

  await openAgentPage(page, "/agent");
  await expect(page.getByText("Total tickets", { exact: true })).toBeVisible();
  await expect(page.getByText("Could not load active conversations.")).toBeVisible();
  await expect(page.getByText("No active sessions.")).toHaveCount(0);

  const refresh = page.getByRole("button", { name: "Refresh", exact: true });
  await refresh.click();
  await expect(page.getByText("Order needs help")).toBeVisible();
  await refresh.click();
  await expect(page.getByText("Could not refresh active conversations. Showing the last successful result.")).toBeVisible();
  await expect(page.getByText("Order needs help")).toBeVisible();
});

test("ticket lookup distinguishes missing and failed requests", async ({ page }) => {
  await page.route("**/api/v1/tickets?*", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/v1/tickets/17", (route) => route.fulfill({ status: 404 }));
  await page.route("**/api/v1/tickets/91", (route) => route.fulfill({ status: 503 }));

  await openAgentPage(page, "/agent/tickets");
  const field = page.getByRole("textbox", { name: "Ticket number" });
  const search = page.getByRole("button", { name: "Search", exact: true });
  await field.fill("17");
  await search.click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveText("Ticket #17 was not found.");
  await field.fill("91");
  await search.click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveText("Could not open the ticket. Please try again.");
});

test("staff explicitly review a demo refund and receive its receipt", async ({ page }) => {
  const ticket = {
    id: 17, status: "escalated", subject: "Original-method refund reconciliation", priority: "medium",
    type: "billing", customer_id: 17, demo_refund: true,
    refund_reconciliation: {
      amount_inr: "400.50", acceptance_id: "0104726e-aaad-43d6-82e4-3c4cdb87da5f",
      items: [{ name: "Headphones", quantity: 2, line_id: 18 }], line_amounts: { 18: "400.50" },
    },
  };
  let count = 0;
  await page.route("**/api/v1/tickets?*", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/v1/tickets/17", (route) => route.fulfill({ json: ticket }));
  await page.route("**/api/v1/tickets/17/photo-receipts", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/v1/tickets/17/simulate-refund", (route) => {
    count++;
    expect(route.request().postDataJSON()).toEqual({ acceptance_id: ticket.refund_reconciliation.acceptance_id });
    return route.fulfill({ json: { status: "refund_settled", at: "2026-12-20T11:00:00Z" } });
  });
  await openAgentPage(page, "/agent/tickets");
  await page.getByRole("textbox", { name: "Ticket number" }).fill("17");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await page.getByRole("button", { name: "Review demo refund" }).click();
  expect(count).toBe(0);
  await page.getByRole("button", { name: "Confirm simulated refund" }).click();
  await expect(page.getByText("Demo refund settled. No real money moved.")).toBeVisible();
  expect(count).toBe(1);
});
