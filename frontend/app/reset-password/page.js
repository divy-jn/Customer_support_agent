import PasswordRecovery from "./PasswordRecovery";

export default async function ResetPasswordPage({ searchParams }) {
  const { portal } = await searchParams;
  const signInPath = portal === "admin" ? "/admin" : portal === "staff" ? "/agent" : "/support";
  return <PasswordRecovery signInPath={signInPath} />;
}
