import test from "node:test";
import assert from "node:assert/strict";
import { requestDemoLogin } from "../app/lib/test-login.mjs";

for (const role of ["customer", "agent", "admin"]) {
  test(role + " can start with no saved credentials", async () => {
    const session = { principal: { role }, access_token: "app-token" };
    const result = await requestDemoLogin(role, async (path, options) => {
      assert.equal(path, "/api/auth/test-login/" + role);
      assert.equal(options.method, "POST");
      assert.equal(options.headers["X-Test-Login"], "1");
      assert.equal(options.body, undefined);
      return Response.json(session);
    });
    assert.deepEqual(result, session);
  });
}

test("rejects unavailable or mismatched demo sessions", async () => {
  await assert.rejects(requestDemoLogin("agent", async () => Response.json({ principal: { role: "admin" } })), /Unexpected/);
  await assert.rejects(requestDemoLogin("admin", async () => new Response(null, { status: 503 })), /unavailable/);
  await assert.rejects(requestDemoLogin("admin", async () => Response.json({ principal: { role: "agent" } })), /Unexpected/);
});
