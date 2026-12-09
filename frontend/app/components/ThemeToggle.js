"use client";

import { setTheme, useTheme } from "./ThemeProvider";

export default function ThemeToggle({ className = "" }) {
  const dark = useTheme() === "dark";
  return (
    <button type="button" aria-label="Dark mode" aria-pressed={dark}
      title={dark ? "Switch to light mode" : "Switch to dark mode"}
      className={`ui-button ui-button-ghost size-9 shrink-0 ${className}`}
      onClick={() => setTheme(dark ? "light" : "dark")}>
      <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
        {dark
          ? <><circle cx="12" cy="12" r="4" /><path d="M12 2v2m0 16v2M4.93 4.93l1.42 1.42m11.3 11.3 1.42 1.42M2 12h2m16 0h2M4.93 19.07l1.42-1.42m11.3-11.3 1.42-1.42" /></>
          : <path d="M20.8 14.15A9 9 0 0 1 9.85 3.2 9 9 0 1 0 20.8 14.15Z" />}
      </svg>
    </button>
  );
}
