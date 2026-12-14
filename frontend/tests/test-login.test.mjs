import test from "node:test";
import assert from "node:assert/strict";
import { getTestLogin } from "../app/lib/test-login.mjs";

const customer = "customer@csa.divyjain.me";
const admin = "admin@csa.divyjain.me";
const browserWith = get => ({ PasswordCredential: class {}, navigator: { credentials: { get } } });

test("matching autofill signs in without opening a second chooser", async () => {
  const fields = new FormData();
  fields.set("email", customer.toUpperCase());
  fields.set("password", "fixture");
  assert.deepEqual(await getTestLogin("customer", fields, {}), { email: customer, password: "fixture" });
});

test("admin requests explicit browser selection and uses only the matching credential", async () => {
  const browser = browserWith(async options => {
    assert.deepEqual(options, { password: true, mediation: "required" });
    return { type: "password", id: admin, password: "fixture" };
  });
  assert.deepEqual(await getTestLogin("admin", new FormData(), browser), { email: admin, password: "fixture" });
});

test("a different account, cancellation or unsupported browser leaves sign-in manual", async () => {
  const fields = new FormData();
  fields.set("email", admin);
  fields.set("password", "unrelated");
  for (const browser of [{}, browserWith(async () => null), browserWith(async () => {
    throw new Error("cancelled");
  }), browserWith(async () => ({ type: "password", id: admin, password: "other" }))]) {
    assert.deepEqual(await getTestLogin("customer", fields, browser), { email: customer, password: null });
  }
});
