// Account names are public identifiers. Passwords stay with the browser's password manager.
export const accounts = {
  customer: "customer@csa.divyjain.me",
  admin: "admin@csa.divyjain.me",
};

export async function getTestLogin(portal, fields, browser = window) {
  const email = accounts[portal];
  if (!email) throw new Error("Unknown test account.");
  const matches = (value) => value?.trim().toLowerCase() === email;

  // Some password managers populate the inputs without updating React state.
  if (matches(fields.get("email")) && fields.get("password")) {
    return { email, password: fields.get("password") };
  }

  if (browser.PasswordCredential && browser.navigator.credentials?.get) {
    try {
      const saved = await browser.navigator.credentials.get({ password: true, mediation: "required" });
      if (saved?.type === "password" && matches(saved.id) && saved.password) {
        return { email, password: saved.password };
      }
    } catch {
      // A cancelled or unavailable account chooser falls back to standard sign-in.
    }
  }
  return { email, password: null };
}
