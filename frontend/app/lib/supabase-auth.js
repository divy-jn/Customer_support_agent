import { accounts, getTestLogin } from "./test-login.mjs";
import { API_BASE, SUPABASE_URL, SUPABASE_ANON_KEY } from "./api";

const tokenKeys = {
  customer: "intellisupport_customer_app_jwt",
  staff: "intellisupport_staff_app_jwt",
};
const STAFF_ROLE_KEY = "intellisupport_staff_role";
const AUTH_CHANGE = "intellisupport-auth-change";

function tokenExpiry(token) {
  if (!token) return 0;
  try {
    // Used for session display only. The API verifies signature and permissions.
    const payload = JSON.parse(atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/")));
    return Number.isFinite(payload.exp) ? payload.exp * 1000 : 0;
  } catch {
    return 0;
  }
}

export function getPortalToken(portal) {
  if (typeof window === "undefined") return null;
  const token = localStorage.getItem(tokenKeys[portal]);
  return tokenExpiry(token) > Date.now() ? token : null;
}

export function getStaffRole() {
  return getPortalToken("staff") ? localStorage.getItem(STAFF_ROLE_KEY) : null;
}

export function subscribeToAuth(onChange) {
  let expiryTimer;
  function scheduleExpiry() {
    window.clearTimeout(expiryTimer);
    const now = Date.now();
    const nextExpiry = Math.min(...Object.values(tokenKeys)
      .map((key) => tokenExpiry(localStorage.getItem(key)))
      .filter((expiry) => expiry > now));
    if (Number.isFinite(nextExpiry)) {
      expiryTimer = window.setTimeout(update, Math.min(nextExpiry - now, 2 ** 31 - 1));
    }
  }

  function update() {
    scheduleExpiry();
    onChange();
  }

  scheduleExpiry();
  window.addEventListener(AUTH_CHANGE, update);
  window.addEventListener("storage", update);
  window.addEventListener("pageshow", update);
  document.addEventListener("visibilitychange", update);
  return () => {
    window.clearTimeout(expiryTimer);
    window.removeEventListener(AUTH_CHANGE, update);
    window.removeEventListener("storage", update);
    window.removeEventListener("pageshow", update);
    document.removeEventListener("visibilitychange", update);
  };
}

export function signOut(portal) {
  localStorage.removeItem(tokenKeys[portal]);
  if (portal === "staff") localStorage.removeItem(STAFF_ROLE_KEY);
  window.dispatchEvent(new Event(AUTH_CHANGE));
}

export function signOutIfCurrent(portal, token) {
  if (localStorage.getItem(tokenKeys[portal]) === token) signOut(portal);
}

export const rememberedKey = account => `test-login-enabled:${account}`;

function testRequest(account, method, body) {
  return fetch(`/api/auth/test-login/${account}`, {
    method, headers: { "Content-Type": "application/json", "X-Test-Login": "1" },
    credentials: "same-origin", cache: "no-store", body: body && JSON.stringify(body),
  });
}

export async function forgetTestLogin(account) {
  const response = await testRequest(account, "DELETE");
  if (!response.ok) throw new Error("Could not remove the saved test login.");
  localStorage.removeItem(rememberedKey(account));
  window.dispatchEvent(new Event(AUTH_CHANGE));
}

async function testSession(account, refreshToken) {
  const response = await testRequest(account, "POST", refreshToken ? { refresh_token: refreshToken } : {});
  if (!refreshToken && [401, 403, 404].includes(response.status)) {
    localStorage.removeItem(rememberedKey(account));
    window.dispatchEvent(new Event(AUTH_CHANGE));
    return null;
  }
  if (!response.ok) throw new Error("Test login unavailable. Try signing in without remembering this device.");
  const body = await response.json();
  if (body.principal?.role !== account) throw new Error("Unexpected test account.");
  localStorage.setItem(rememberedKey(account), "1");
  return saveSession(account === "admin" ? "staff" : "customer", body);
}

export async function signInFromForm(portal, account, form, useSaved) {
  const fields = new FormData(form);
  if (useSaved && localStorage.getItem(rememberedKey(account))) {
    const principal = await testSession(account);
    if (principal) return principal;
  }
  const login = useSaved ? await getTestLogin(account, fields)
    : { email: fields.get("email"), password: fields.get("password") };
  if (!login.password) return null;
  const remember = account && fields.has("rememberTest") && login.email.trim().toLowerCase() === accounts[account];
  return signIn(portal, login.email, login.password, remember ? account : null);
}

export async function signIn(portal, email, password, remember = null) {
  if (!SUPABASE_URL || !SUPABASE_ANON_KEY) {
    throw new Error("Sign-in is unavailable because Supabase Auth is not configured.");
  }

  const auth = await fetch(`${SUPABASE_URL}/auth/v1/token?grant_type=password`, {
    method: "POST",
    headers: { "Content-Type": "application/json", apikey: SUPABASE_ANON_KEY },
    body: JSON.stringify({ email: email.trim(), password }),
  });
  if (!auth.ok) {
    throw new Error(auth.status >= 500
      ? "Sign-in is temporarily unavailable."
      : "Check your email and password and confirm your email before signing in.");
  }
  const { access_token: supabaseToken, refresh_token: refreshToken } = await auth.json();
  if (remember && refreshToken) return testSession(remember, refreshToken);
  if (!supabaseToken) throw new Error("Supabase did not return a sign-in token.");

  const exchange = await fetch(`${API_BASE}/api/auth/supabase/exchange`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${supabaseToken}` },
    body: JSON.stringify({ portal }),
  });
  if (!exchange.ok) {
    const error = await exchange.json().catch(() => ({}));
    throw new Error(error.detail || `Sign-in failed (${exchange.status}).`);
  }
  return saveSession(portal, await exchange.json());
}

function saveSession(portal, { access_token: token, principal }) {
  const roles = portal === "staff" ? ["agent", "admin"] : ["customer"];
  if (!token || !roles.includes(principal?.role)) throw new Error("Invalid application session.");

  localStorage.setItem(tokenKeys[portal], token);
  if (portal === "staff") localStorage.setItem(STAFF_ROLE_KEY, principal.role);
  window.dispatchEvent(new Event(AUTH_CHANGE));
  return principal;
}

function recoveryHeaders() {
  if (!SUPABASE_URL || !SUPABASE_ANON_KEY) {
    throw new Error("Password recovery is unavailable because Supabase Auth is not configured.");
  }
  return { "Content-Type": "application/json", apikey: SUPABASE_ANON_KEY };
}

export async function verifyResetCode(email, code) {
  const response = await fetch(`${SUPABASE_URL}/auth/v1/verify`, {
    method: "POST",
    headers: recoveryHeaders(),
    body: JSON.stringify({ type: "recovery", email: email.trim(), token: code.trim() }),
  });
  if (response.status === 429) throw new Error("Too many attempts. Please try again later.");
  if (!response.ok) {
    throw new Error(response.status >= 500
      ? "Password reset is temporarily unavailable."
      : "Check the account email and reset code, or ask for a fresh code.");
  }
  const { access_token } = await response.json();
  if (!access_token) throw new Error("Could not verify the reset code.");
  return access_token;
}

export async function resetPassword(token, password) {
  const response = await fetch(`${SUPABASE_URL}/auth/v1/user`, {
    method: "PUT",
    headers: { ...recoveryHeaders(), Authorization: `Bearer ${token}` },
    body: JSON.stringify({ password }),
  });
  if (!response.ok) {
    const { code, msg } = await response.json().catch(() => ({}));
    if (code === "weak_password" || code === "same_password") {
      throw new Error(msg || "Choose a different, stronger password.");
    }
    if (response.status === 401 || response.status === 403) {
      const expired = new Error("This reset session has expired. Use a fresh reset code.");
      expired.code = "reset_session_expired";
      throw expired;
    }
    throw new Error("Could not update your password. Please try again.");
  }
}
