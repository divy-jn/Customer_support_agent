import { expect, test } from "@playwright/test";

const firstId = "session-001";
const secondId = "session-002";

async function mockQueue(page) {
  const claims = Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url");
  await page.addInitScript((token) => {
    localStorage.setItem("intellisupport_staff_app_jwt", token);
    localStorage.setItem("intellisupport_staff_role", "agent");
  }, `test.${claims}.test`);
  await page.route("**/api/v1/dashboard/sessions", (route) => route.fulfill({
    json: {
      active_sessions: [firstId, secondId].map((session_id, index) => ({
        session_id,
        last_message: index ? "When will my parcel arrive?" : "Can you check my order?",
        message_count: 1,
        mode: "human",
        escalated: index === 1,
      })),
    },
  }));
}

test("filters the live queue by session search and escalation", async ({ page }) => {
  await mockQueue(page);
  await page.goto("/agent/sessions");
  const queue = page.getByRole("region", { name: "Live sessions" });
  const first = queue.getByRole("button", { name: /Can you check my order/ });
  const second = queue.getByRole("button", { name: /When will my parcel arrive/ });
  const search = queue.getByRole("searchbox", { name: "Search sessions" });
  await expect(first).toBeVisible();
  await expect(second).toBeVisible();

  await search.fill("001");
  await expect(first).toBeVisible();
  await expect(second).toHaveCount(0);
  await queue.getByRole("button", { name: "Escalated", exact: true }).click();
  await expect(queue.getByRole("status")).toHaveText("No sessions match your filters.");
  await search.fill("parcel");
  await expect(first).toHaveCount(0);
  await expect(second).toBeVisible();

  await queue.getByRole("button", { name: "All", exact: true }).click();
  await search.clear();
  await expect(first).toBeVisible();
  await expect(second).toBeVisible();
});

test("uses server mode, lets agents edit a saved reply, and delivers one message", async ({ page }) => {
  await mockQueue(page);
  const received = [];
  let socket;
  await page.routeWebSocket(/\/ws\/agent\//, (route) => {
    socket = route;
    route.onMessage((raw) => received.push(JSON.parse(raw)));
  });

  await page.goto("/agent/sessions");
  await page.getByRole("button", { name: /Can you check my order/ }).click();
  const takeover = page.getByRole("button", { name: "Take over chat" });
  await expect(takeover).toBeDisabled();
  await expect.poll(() => Boolean(socket)).toBe(true);

  // The queue's cached human mode must not override the socket's initial AI mode.
  socket.send(JSON.stringify({ type: "session_state", conversation_history: [], mode: "ai" }));
  await expect(takeover).toBeEnabled();
  await takeover.click();
  await expect(takeover).toBeDisabled();
  await expect.poll(() => received.at(-1)?.type).toBe("takeover");
  socket.send(JSON.stringify({ type: "mode_change", mode: "human" }));
  const release = page.getByRole("button", { name: "Return to AI" });
  await expect(release).toBeEnabled();

  await page.getByRole("button", { name: "Saved replies" }).click();
  await page.getByRole("button", { name: "Checking" }).click();
  const draft = page.getByRole("textbox", { name: "Reply to customer" });
  await expect(draft).toHaveValue(/look into this/);
  await draft.fill("I’ll check this order now.");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(draft).toHaveValue("I’ll check this order now.");
  await expect.poll(() => received.at(-1)?.type).toBe("agent_message");
  const sent = received.at(-1);
  const echo = JSON.stringify({
    type: "human_message",
    message_id: sent.client_message_id,
    message: sent.message,
    timestamp: "2026-12-08T09:41:00Z",
  });
  socket.send(echo);
  socket.send(echo);
  await expect(page.getByRole("log").getByText(sent.message)).toHaveCount(1);
  await expect(draft).toHaveValue("");

  await release.click();
  await expect(release).toBeDisabled();
  await expect.poll(() => received.at(-1)?.type).toBe("release");
  socket.send(JSON.stringify({ type: "mode_change", mode: "ai" }));
  await expect(takeover).toBeEnabled();
});

test("keeps separate drafts and reconciles a reply whose acknowledgement was lost", async ({ page }) => {
  await mockQueue(page);
  const storedHistory = new Map();
  await page.routeWebSocket(/\/ws\/agent\//, (socket) => {
    const id = new URL(socket.url()).pathname.split("/").at(-1);
    socket.send(JSON.stringify({
      type: "session_state",
      mode: "human",
      conversation_history: storedHistory.get(id) || [],
    }));
    socket.onMessage((raw) => {
      const message = JSON.parse(raw);
      if (message.type !== "agent_message") return;
      storedHistory.set(id, [{
        role: "agent",
        human_agent: true,
        content: message.message,
        message_id: message.client_message_id,
      }]);
      socket.close();
    });
  });

  await page.goto("/agent/sessions");
  const first = page.getByRole("button", { name: /Can you check my order/ });
  const second = page.getByRole("button", { name: /When will my parcel arrive/ });
  const back = page.getByRole("button", { name: "Back to sessions" });
  const draft = page.getByRole("textbox", { name: "Reply to customer" });
  await first.click();
  await draft.fill("Draft for the first customer");
  if (await back.isVisible()) await back.click();
  await second.click();
  await expect(draft).toHaveValue("");
  if (await back.isVisible()) await back.click();
  await first.click();
  await expect(draft).toHaveValue("Draft for the first customer");

  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByText("Checking whether your reply was delivered…")).toBeVisible();
  await expect(draft).toHaveValue("");
  await expect(page.getByRole("log").getByText("Draft for the first customer")).toBeVisible();
});
