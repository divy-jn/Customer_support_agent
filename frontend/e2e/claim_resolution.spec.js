import { expect, test } from "@playwright/test";

const claim = "5ef33b13-656c-49bd-b90f-04789f4dfa90";
const receipt = "2a59d23e-c67a-4865-a211-75e1a1627f81";
const path = "**/api/v1/claims/" + claim;
const line = { line_id: 18, name: "Headphones", quantity: 2, unit_price_inr: "200.25" };
const refund = { type: "original_payment_method", payment_method: "Card", estimated_business_days: [5, 7], confirmation_reference: "refund-v1" };
const credit = { type: "optional_store_credit", valid_calendar_months: 12, confirmation_reference: "credit-v1" };
const offer = { claim_id: claim, receipt_id: receipt, amount_inr: "400.50", status: "offer_available", items: [line], options: [refund, credit] };
const event = { status: "choice_recorded", at: "2026-12-20T12:00:00Z", amount_inr: "400.50" };

async function openClaim(page) {
  const payload = Buffer.from(JSON.stringify({ sub: "17", exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url");
  await page.addInitScript((token) => {
    localStorage.setItem("intellisupport_customer_app_jwt", token);
    localStorage.setItem("intellisupport_customer", JSON.stringify({ id: 17, name: "Gina", email: "gina@example.test" }));
  }, `test.${payload}.test`);
  await page.routeWebSocket(/\/ws\/chat/, (socket) => socket.send(JSON.stringify({
    type: "system", session_id: "test-claim", history: [],
    order_triage: { state: { step: "review", order: { id: 7, status: "delivered" }, issue: "wrong_item",
      issue_label: "Wrong item", selected_lines: [line], claim_id: claim } },
  })));
  await page.route(path + "/photos", (route) => route.fulfill({ json: { status: "photos_received", receipt_id: receipt } }));
  await page.route(path + "/photo-receipts/*/processing-status", (route) =>
    route.fulfill({ json: { receipt_id: receipt, processing_status: "review_complete" } }));
  await page.route(path + "/resolution-offer", (route) => route.fulfill({ json: offer }));
  await page.goto("/support");
  const panel = page.getByRole("region", { name: "Claim resolution" });
  await expect(panel).toContainText("400.50");
  return panel;
}

test("lost confirmation retries with one key and shows the credit receipt", async ({ page }) => {
  const requests = [];
  await page.route(path + "/resolution-offer/confirm", (route) => {
    requests.push([route.request().headers()["idempotency-key"], route.request().postDataJSON()]);
    if (requests.length === 1) return route.abort();
    return route.fulfill({ json: { ...offer, status: "choice_recorded", option: credit } });
  });
  await page.route(path + "/resolution-history", (route) => route.fulfill({
    json: [event, { ...event, status: "credit_issued", expires_at: "2027-12-20T12:00:00Z" }],
  }));
  const panel = await openClaim(page);
  await panel.getByRole("button", { name: /Store credit/ }).click();
  expect(requests).toHaveLength(0);
  await panel.getByRole("button", { name: "Confirm choice" }).click();
  await panel.getByRole("button", { name: "Retry this choice" }).click();
  await expect(panel).toContainText("Store credit issued");
  await expect(panel).toContainText("2027");
  expect(requests).toHaveLength(2);
  expect(requests[0][0]).toBeTruthy();
  expect(requests[0][1]).toEqual({ confirmation_reference: "credit-v1" });
  expect(requests[1]).toEqual(requests[0]);
});

test("changed terms require a new choice and explicit confirmation before review", async ({ page }) => {
  const keys = [];
  const revised = { ...refund, confirmation_reference: "refund-v2", estimated_business_days: [7, 10] };
  await page.route(path + "/resolution-offer/confirm", (route) => {
    keys.push(route.request().headers()["idempotency-key"]);
    if (keys.length === 1) return route.fulfill({ status: 409, json: {
      status: "offer_changed", offer: { ...offer, options: [revised] },
    } });
    expect(route.request().postDataJSON()).toEqual({ confirmation_reference: "refund-v2" });
    return route.fulfill({ json: { ...offer, status: "choice_recorded", option: revised } });
  });
  let settled = false;
  await page.route(path + "/resolution-history", (route) => route.fulfill({ json: [
    event, { ...event, status: "refund_queued" }, ...(settled ? [{ ...event, status: "refund_settled" }] : []),
  ] }));
  const panel = await openClaim(page);
  await panel.getByRole("button", { name: /Original payment/ }).click();
  await panel.getByRole("button", { name: "Confirm choice" }).click();
  await expect(panel).toContainText("The offer changed");
  await expect(panel.getByRole("button", { name: "Confirm choice" })).toHaveCount(0);
  await panel.getByRole("button", { name: /7–10 business days/ }).click();
  expect(keys).toHaveLength(1);
  await panel.getByRole("button", { name: "Confirm choice" }).click();
  await expect(panel).toContainText("Sent for specialist review");
  await expect(panel).not.toContainText("Demo refund settled");
  expect(new Set(keys).size).toBe(2);
  settled = true;
  await panel.getByRole("button", { name: "Refresh status" }).click();
  await expect(panel).toContainText("Demo refund settled");
});

test("previous choices can be reopened from history without making a new offer", async ({ page }) => {
  await page.route("**/api/v1/customers/17/history", (r) => r.fulfill({ json: { recent_tickets: [], recent_orders: [] } }));
  await page.route("**/api/v1/me/conversations", (r) => r.fulfill({ json: { items: [] } }));
  await page.route("**/api/v1/me/resolutions?offset=0", (r) => r.fulfill({ json: { items: [
    { claim_id: claim, order_id: 7, amount_inr: "400.50", option: refund, accepted_at: event.at },
  ] } }));
  await page.route(path + "/resolution-history", (r) => r.fulfill({ json: [
    event, { ...event, status: "refund_queued" }, { ...event, status: "refund_settled" },
  ] }));
  await openClaim(page);
  await page.getByRole("button", { name: "View history for Gina" }).click();
  const history = page.getByRole("dialog", { name: "Support history" });
  await history.getByRole("button", { name: "Refunds and credits" }).click();
  await history.getByRole("button", { name: /Order #7 .* Refund/ }).click();
  await expect(history).toContainText("Demo refund settled");
  await expect(history.getByRole("button", { name: "Confirm choice" })).toHaveCount(0);
});
