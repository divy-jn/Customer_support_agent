"use client";

import { useSearchParams } from "next/navigation";

export default function PasswordResetNotice() {
  const params = useSearchParams();
  if (params.get("password") !== "updated") return null;
  return (
    <p role="status" className="rounded-lg border border-[var(--status-success-border)] bg-[var(--status-success-bg)] p-3 text-sm text-[var(--status-success-ink)]">
      Password updated. Sign in with your new password.
    </p>
  );
}
