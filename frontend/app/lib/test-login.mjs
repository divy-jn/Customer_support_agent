export async function requestDemoLogin(account, send = fetch) {
  if (!["customer", "agent", "admin"].includes(account)) throw new Error("Unknown demo account.");
  const response = await send("/api/auth/test-login/" + account, {
    method: "POST", headers: { "X-Test-Login": "1" },
    credentials: "same-origin", cache: "no-store",
  });
  if (!response.ok) throw new Error("Demo sign-in is unavailable. Please try again later.");
  const session = await response.json();
  if (session.principal?.role !== account) throw new Error("Unexpected demo account.");
  return session;
}
