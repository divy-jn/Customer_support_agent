export const THEME_KEY = "support-team-theme";

export const themeBootstrap = `try {
  document.documentElement.dataset.theme =
    localStorage.getItem(${JSON.stringify(THEME_KEY)}) === "dark" ? "dark" : "light";
} catch {}`;
