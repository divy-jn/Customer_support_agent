"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { resetPassword, verifyResetCode } from "../lib/supabase-auth";

const inputClass = "form-input";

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
    <main className="grid min-h-dvh place-items-center p-4 sm:p-6">
      <div className="glass-card grid w-full max-w-md gap-4 p-6 sm:p-8">
        <p className="text-sm font-semibold text-[var(--accent-hover)]">Support Team</p>
        <h1 className="text-2xl font-semibold tracking-tight">Reset your password</h1>
        <p id="reset-code-help" className="text-sm text-[var(--text-secondary)]">Use the one-time code your demo organizer gave you for this email address.</p>
        <form onSubmit={submit}>
          <fieldset disabled={busy} className="grid gap-3">
            <label className="grid gap-1">Account email
              <input className={inputClass} type="email" name="email" autoComplete="username" onChange={clearVerification} required />
            </label>
            <label className="grid gap-1">Reset code
              <input className={inputClass} type="text" name="code" inputMode="numeric" autoComplete="one-time-code" aria-describedby="reset-code-help" onChange={clearVerification} required />
            </label>
            <label className="grid gap-1">New password
              <input className={inputClass} type="password" name="password" autoComplete="new-password" required />
            </label>
            <label className="grid gap-1">Confirm new password
              <input className={inputClass} type="password" name="confirm" autoComplete="new-password" ref={confirmInput}
                aria-invalid={mismatch || undefined} aria-describedby={mismatch ? "reset-error" : undefined} required />
            </label>
            {error && <p id="reset-error" role="alert" className="text-sm text-red-300">{error}</p>}
            <button type="submit" className="btn-glow min-h-11 p-2" disabled={busy}>
              {busy ? "Saving…" : "Save password"}
            </button>
          </fieldset>
        </form>
        <Link className="text-sm text-[var(--accent-hover)] underline underline-offset-4" href={signInPath}>Back to sign in</Link>
      </div>
    </main>
  );
}
