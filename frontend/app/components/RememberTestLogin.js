"use client";

import { useState, useSyncExternalStore } from "react";
import { forgetTestLogin, rememberedKey, subscribeToAuth } from "../lib/supabase-auth";
import { accounts } from "../lib/test-login.mjs";

export default function RememberTestLogin({ account, email, busy }) {
  const remembered = useSyncExternalStore(subscribeToAuth,
    () => Boolean(localStorage.getItem(rememberedKey(account))), () => false);
  const [message, setMessage] = useState("");

  return (
    <>
      {email.trim().toLowerCase() === accounts[account] && (
        <label className="flex items-start gap-2 text-sm">
          <input className="mt-1" type="checkbox" name="rememberTest" disabled={busy} />
          Remember this test login for 8 hours, even after sign-out. Use only on a private device.
        </label>
      )}
      {remembered && (
        <button type="button" disabled={busy} className="ui-link text-sm" onClick={async () => {
          try {
            await forgetTestLogin(account);
            setMessage("Test login removed from this device.");
          } catch {
            setMessage("Could not forget this login. Please retry.");
          }
        }}>Forget test login on this device</button>
      )}
      {message && <p className="text-sm" role="status">{message}</p>}
    </>
  );
}
