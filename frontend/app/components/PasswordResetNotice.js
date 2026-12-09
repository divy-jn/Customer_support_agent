"use client";

import { useSearchParams } from "next/navigation";

export default function PasswordResetNotice() {
  const params = useSearchParams();
  if (params.get("password") !== "updated") return null;
  return (
    <p role="status" className="rounded-lg border border-emerald-400/30 bg-emerald-400/10 p-3 text-sm text-emerald-200">
      Password updated. Sign in with your new password.
    </p>
  );
}
