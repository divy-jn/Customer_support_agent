import { defineConfig } from "@playwright/test";
import base from "./playwright.config";

export default defineConfig({
  ...base,
  testMatch: [
    "project_home.spec.js",
    "claim_resolution.spec.js",
    "supabase_auth.spec.js",
    "password_recovery.spec.js",
    "workspace.spec.js",
    "theme.spec.js",
    "live_sessions.spec.js",
    "admin_workspace.spec.js",
    "agent_workspace.spec.js",
  ],
  use: {
    ...base.use,
    video: "off",
  },
  webServer: base.webServer[1],
});
