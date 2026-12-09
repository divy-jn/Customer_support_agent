"use client";

import { createContext, useContext, useSyncExternalStore } from "react";
import { THEME_KEY } from "../lib/theme";

const themeEvent = "support-theme-change";
const ThemeContext = createContext("light");
const serverTheme = () => "light";

function readTheme() {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

function subscribe(onChange) {
  function syncStorage(event) {
    if (event.key !== THEME_KEY && event.key !== null) return;
    document.documentElement.dataset.theme = event.newValue === "dark" ? "dark" : "light";
    onChange();
  }

  window.addEventListener(themeEvent, onChange);
  window.addEventListener("storage", syncStorage);
  return () => {
    window.removeEventListener(themeEvent, onChange);
    window.removeEventListener("storage", syncStorage);
  };
}

export function setTheme(theme) {
  document.documentElement.dataset.theme = theme;
  try {
    localStorage.setItem(THEME_KEY, theme);
  } catch {}
  window.dispatchEvent(new Event(themeEvent));
}

export function useTheme() {
  return useContext(ThemeContext);
}

export default function ThemeProvider({ children }) {
  const theme = useSyncExternalStore(subscribe, readTheme, serverTheme);
  return <ThemeContext.Provider value={theme}>{children}</ThemeContext.Provider>;
}
