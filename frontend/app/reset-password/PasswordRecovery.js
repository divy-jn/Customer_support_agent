"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { requestPasswordReset, resetPassword } from "../lib/supabase-auth";

const inputClass = "rounded-lg border border-[var(--border)] bg-[var(--bg-input)] p-2";
const linkClass = "text-sm text-indigo-400 underline";

export default function PasswordRecovery() {
  const [token, setToken] = useState(() => {
    const fragment = new URLSearchParams(window.location.hash.slice(1));
    return fragment.get("type") === "recovery" && !fragment.has("error")
      ? fragment.get("access_token") || ""
      : "";
  });
  const [status, setStatus] = useState("form");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(() => {
    if (!token && (window.location.hash || window.location.search)) {
      return "This link is invalid or has expired. Request a new reset link.";
    }
    return "";
  });

  useEffect(() => {
    if (window.location.hash || window.location.search) {
      window.history.replaceState(window.history.state, "", window.location.pathname);
    }
  }, []);

  async function submit(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    setError("");
    if (token && fields.get("password") !== fields.get("confirm")) {
      setError("The passwords do not match.");
      return;
    }
    setBusy(true);
    try {
      if (token) {
        await resetPassword(token, fields.get("password"));
        setToken("");
        setStatus("updated");
      } else {
        await requestPasswordReset(fields.get("email"));
        setStatus("sent");
      }
      form.reset();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="grid min-h-screen place-items-center p-6">
      <div className="glass-card grid w-full max-w-sm gap-4 p-6">
        <h1 className="text-xl font-bold">Reset your password</h1>
        {status === "updated" ? (
          <p role="status">Your password was updated. Sign in with your new password.</p>
        ) : status === "sent" ? (
          <p role="status">If an account exists for that email, you’ll receive a password reset link. Check your inbox and spam folder.</p>
        ) : (
          <form key={token ? "update" : "request"} onSubmit={submit} className="grid gap-3">
            {token ? (
              <>
                <label className="grid gap-1">New password
                  <input className={inputClass} type="password" name="password" autoComplete="new-password" required />
                </label>
                <label className="grid gap-1">Confirm new password
                  <input className={inputClass} type="password" name="confirm" autoComplete="new-password" required />
                </label>
              </>
            ) : (
              <label className="grid gap-1">Account email
                <input className={inputClass} type="email" name="email" autoComplete="email" required />
              </label>
            )}
            {error && <p role="alert" className="text-sm text-red-400">{error}</p>}
            <button disabled={busy} className="rounded-lg bg-indigo-600 p-2 text-white disabled:opacity-50">
              {token ? (busy ? "Updating…" : "Update password") : (busy ? "Sending…" : "Send reset link")}
            </button>
          </form>
        )}
        {(token || status === "sent") && (
          <button className={linkClass} disabled={busy} onClick={() => {
            setToken("");
            setError("");
            setStatus("form");
          }}>Request another reset link</button>
        )}
        <nav aria-label="Sign-in options" className="flex flex-wrap gap-3">
          <Link className={linkClass} href="/">Customer sign-in</Link>
          <Link className={linkClass} href="/agent">Staff sign-in</Link>
          <Link className={linkClass} href="/admin">Admin sign-in</Link>
        </nav>
      </div>
    </main>
  );
}
