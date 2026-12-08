import { API_BASE, SUPABASE_URL, SUPABASE_ANON_KEY } from "./api";

const tokenKeys = {
  customer: "intellisupport_customer_app_jwt",
  staff: "intellisupport_staff_app_jwt",
};
const STAFF_ROLE_KEY = "intellisupport_staff_role";
const AUTH_CHANGE = "intellisupport-auth-change";

export function getPortalToken(portal) {
  if (typeof window === "undefined") return null;
  const token = localStorage.getItem(tokenKeys[portal]);
  if (!token) return null;
  try {
    // Check expiry for the UI. The API verifies the signature and permissions.
    const payload = JSON.parse(atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/")));
    return payload.exp * 1000 > Date.now() ? token : null;
  } catch {
    return null;
  }
}

export function getStaffRole() {
  return getPortalToken("staff") ? localStorage.getItem(STAFF_ROLE_KEY) : null;
}

export function subscribeToAuth(onChange) {
  window.addEventListener(AUTH_CHANGE, onChange);
  window.addEventListener("storage", onChange);
  return () => {
    window.removeEventListener(AUTH_CHANGE, onChange);
    window.removeEventListener("storage", onChange);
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

export async function signIn(portal, email, password) {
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
  const { access_token: supabaseToken } = await auth.json();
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
  const { access_token: token, principal } = await exchange.json();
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
      throw new Error("This reset session has expired. Use a fresh reset code.");
    }
    throw new Error("Could not update your password. Please try again.");
  }
}
