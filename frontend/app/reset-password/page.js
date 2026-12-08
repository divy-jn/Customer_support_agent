"use client";

import dynamic from "next/dynamic";

// Supabase returns the recovery session in the browser-only URL fragment.
export default dynamic(() => import("./PasswordRecovery"), { ssr: false });
