"use client";

import Link from "next/link";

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

  async function submit(event) {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      await signIn("staff", email, password);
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
    <main className="grid min-h-dvh place-items-center p-4 sm:p-6">
      <div className="glass-card w-full max-w-md space-y-5 p-6 sm:p-8">
        <p className="text-sm font-semibold text-[var(--accent-hover)]">Support Team</p>
        <h1 ref={heading} tabIndex={-1} className="text-2xl font-semibold tracking-tight">{adminOnly ? "Administrator sign-in" : "Staff sign-in"}</h1>
        {role === "agent" ? (
          <>
            <p role="alert">403 · This page requires an administrator account.</p>
            <button className="rounded-lg bg-indigo-600 px-3 py-2 text-white" onClick={() => signOut("staff")}>
              Switch account
            </button>
          </>
        ) : (
          <form className="grid gap-4" onSubmit={submit}>
            <Suspense fallback={null}><PasswordResetNotice /></Suspense>
            <label className="grid gap-1">Email
              <input className="form-input"
                type="email" autoComplete="username" value={email} onChange={(event) => setEmail(event.target.value)} required />
            </label>
            <label className="grid gap-1">Password
              <input className="form-input"
                type="password" autoComplete="current-password" value={password}
                onChange={(event) => setPassword(event.target.value)} required />
            </label>
            <Link href={adminOnly ? "/reset-password?portal=admin" : "/reset-password?portal=staff"} className="block text-sm text-[var(--accent-hover)] underline underline-offset-4">Forgot password?</Link>
            {error && <p role="alert" className="text-sm text-red-400">{error}</p>}
            <button type="submit" disabled={busy} className="btn-glow min-h-11 p-2">
              {busy ? "Signing in…" : "Sign in"}
            </button>
          </form>
        )}
      </div>
    </main>
  );
}
