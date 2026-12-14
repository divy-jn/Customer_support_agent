"use client";

import { getTestLogin } from "../lib/test-login.mjs";
import Link from "next/link";
import ThemeToggle from "./ThemeToggle";

import { Fragment, Suspense, useEffect, useRef, useState, useSyncExternalStore } from "react";
import PasswordResetNotice from "./PasswordResetNotice";
import { getPortalToken, getStaffRole, signIn, signOut, subscribeToAuth } from "../lib/supabase-auth";

const getStaffToken = () => getPortalToken("staff");
const getServerToken = () => null;

export default function StaffAuthGate({ adminOnly = false, children }) {
  const token = useSyncExternalStore(subscribeToAuth, getStaffToken, getServerToken);
  const role = token ? getStaffRole() : null;
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const heading = useRef(null);
  const previousRole = useRef(role);
  useEffect(() => {
    if (previousRole.current && !role) heading.current?.focus();
    previousRole.current = role;
  }, [role]);

  async function submit(event, testLogin = false) {
    event.preventDefault();
    if (busy) return;
    setError("");
    setBusy(true);
    try {
      const form = testLogin ? event.currentTarget.form : event.currentTarget;
      const login = testLogin ? await getTestLogin("admin", new FormData(form)) : { email, password };
      if (!login.password) {
        setEmail(login.email);
        setError("Choose the saved administrator password or enter it, then sign in.");
        form.elements.namedItem("password").focus();
        return;
      }
      await signIn("staff", login.email, login.password);
    } catch (err) {
      setError(err.message);
    } finally {
      setPassword("");
      setBusy(false);
    }
  }

  if (role === "admin" || (role === "agent" && !adminOnly)) {
    return <Fragment key={token}>{children}</Fragment>;
  }

  return (
    <main className="auth-shell">
      <ThemeToggle className="auth-theme" />
      <div className="auth-card space-y-4">
        <p className="auth-wordmark">Support Team</p>
        <h1 ref={heading} tabIndex={-1} className="text-[22px] font-semibold">{adminOnly ? "Administrator sign-in" : "Staff sign-in"}</h1>
        {role === "agent" ? (
          <>
            <p role="alert">403 · This page requires an administrator account.</p>
            <button className="ui-button ui-button-primary min-h-10 px-3 text-sm" onClick={() => signOut("staff")}>
              Switch account
            </button>
          </>
        ) : (
          <form className="grid gap-4" onSubmit={submit}>
            <Suspense fallback={null}><PasswordResetNotice /></Suspense>
            <label className="grid gap-1">Email
              <input className="ui-input"
                name="email" type="email" autoComplete="username" value={email} onChange={(event) => setEmail(event.target.value)} required />
            </label>
            <label className="grid gap-1">Password
              <input className="ui-input"
                name="password" type="password" autoComplete="current-password" value={password}
                onChange={(event) => setPassword(event.target.value)} required />
            </label>
            <Link href={adminOnly ? "/reset-password?portal=admin" : "/reset-password?portal=staff"} className="ui-link block text-sm">Forgot password?</Link>
            {error && <p role="alert" className="text-sm text-[var(--status-danger-ink)]">{error}</p>}
            <button type="submit" disabled={busy} className="ui-button ui-button-primary min-h-11 w-full p-2">
              {busy ? "Signing in…" : "Sign in"}
            </button>
            {adminOnly && (
              <button type="button" disabled={busy} onClick={(event) => submit(event, true)}
                className="ui-button ui-button-secondary min-h-11 w-full px-4 text-sm">
                Log in as test administrator
              </button>
            )}
          </form>
        )}
      </div>
    </main>
  );
}
