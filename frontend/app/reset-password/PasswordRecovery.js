"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { resetPassword, verifyResetCode } from "../lib/supabase-auth";

const inputClass = "rounded-lg border border-[var(--border)] bg-[var(--bg-input)] p-2";

export default function PasswordRecovery({ signInPath }) {
  const router = useRouter();
  const recoveryToken = useRef(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    setError("");
    if (fields.get("password") !== fields.get("confirm")) {
      setError("The passwords do not match.");
      return;
    }
    setBusy(true);
    try {
      // Keep the verified session in memory so a password-policy retry doesn't consume another code.
      if (!recoveryToken.current) {
        recoveryToken.current = await verifyResetCode(fields.get("email"), fields.get("code"));
      }
      await resetPassword(recoveryToken.current, fields.get("password"));
      recoveryToken.current = null;
      form.reset();
      router.replace(signInPath);
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  }

  function clearVerification() {
    recoveryToken.current = null;
    setError("");
  }

  return (
    <main className="grid min-h-screen place-items-center p-6">
      <div className="glass-card grid w-full max-w-sm gap-4 p-6">
        <h1 className="text-xl font-bold">Reset your password</h1>
        <p className="text-sm">Enter the private reset code from your demo organizer.</p>
        <form onSubmit={submit}>
          <fieldset disabled={busy} className="grid gap-3">
            <label className="grid gap-1">Account email
              <input className={inputClass} type="email" name="email" autoComplete="username" onChange={clearVerification} required />
            </label>
            <label className="grid gap-1">Reset code
              <input className={inputClass} type="text" name="code" inputMode="numeric" autoComplete="one-time-code" onChange={clearVerification} required />
            </label>
            <label className="grid gap-1">New password
              <input className={inputClass} type="password" name="password" autoComplete="new-password" required />
            </label>
            <label className="grid gap-1">Confirm new password
              <input className={inputClass} type="password" name="confirm" autoComplete="new-password" required />
            </label>
            {error && <p role="alert" className="text-sm text-red-400">{error}</p>}
            <button type="submit" className="rounded-lg bg-indigo-600 p-2 text-white disabled:opacity-50" disabled={busy}>
              {busy ? "Saving…" : "Save password"}
            </button>
          </fieldset>
        </form>
        <Link className="text-sm text-indigo-400 underline" href={signInPath}>Back to sign in</Link>
      </div>
    </main>
  );
}
