"use client";

import Link from "next/link";
import ThemeToggle from "../components/ThemeToggle";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { resetPassword, verifyResetCode } from "../lib/supabase-auth";

const inputClass = "ui-input";

export default function PasswordRecovery({ signInPath }) {
  const router = useRouter();
  const recoveryToken = useRef(null);
  const confirmInput = useRef(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [mismatch, setMismatch] = useState(false);

  async function submit(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    setError("");
    if (fields.get("password") !== fields.get("confirm")) {
      setMismatch(true);
      setError("The passwords do not match.");
      confirmInput.current?.focus();
      return;
    }
    setMismatch(false);
    setBusy(true);
    try {
      // Keep the verified session in memory so a password-policy retry doesn't consume another code.
      if (!recoveryToken.current) {
        recoveryToken.current = await verifyResetCode(fields.get("email"), fields.get("code"));
      }
      await resetPassword(recoveryToken.current, fields.get("password"));
      recoveryToken.current = null;
      form.reset();
      router.replace(`${signInPath}?password=updated`);
    } catch (err) {
      if (err.code === "reset_session_expired") recoveryToken.current = null;
      setError(err.message);
      setBusy(false);
    }
  }

  function clearVerification() {
    recoveryToken.current = null;
    setError("");
  }

  return (
    <main className="auth-shell">
      <ThemeToggle className="auth-theme" />
      <div className="auth-card grid gap-4">
        <p className="auth-wordmark">Support Team</p>
        <h1 className="text-[22px] font-semibold">Reset your password</h1>
        <p id="reset-code-help" className="text-sm text-[var(--text-secondary)]">Use the one-time code your demo organizer gave you for this email address.</p>
        <form onSubmit={submit}>
          <fieldset disabled={busy} className="grid gap-4">
            <label className="grid gap-1">Account email
              <input className={inputClass} type="email" name="email" autoComplete="username" onChange={clearVerification} required />
            </label>
            <label className="grid gap-1">Reset code
              <input className={inputClass} type="text" name="code" style={{ fontFamily: "var(--font-mono)" }} inputMode="numeric" autoComplete="one-time-code" aria-describedby="reset-code-help" onChange={clearVerification} required />
            </label>
            <label className="grid gap-1">New password
              <input className={inputClass} type="password" name="password" autoComplete="new-password" required />
            </label>
            <label className="grid gap-1">Confirm new password
              <input className={inputClass} type="password" name="confirm" autoComplete="new-password" ref={confirmInput}
                aria-invalid={mismatch || undefined} aria-describedby={mismatch ? "reset-error" : undefined} required />
            </label>
            {error && <p id="reset-error" role="alert" className="text-sm text-[var(--status-danger-ink)]">{error}</p>}
            <button type="submit" className="ui-button ui-button-primary min-h-11 w-full p-2" disabled={busy}>
              {busy ? "Saving…" : "Save password"}
            </button>
          </fieldset>
        </form>
        <Link className="ui-link text-sm" href={signInPath}>Back to sign in</Link>
      </div>
    </main>
  );
}
