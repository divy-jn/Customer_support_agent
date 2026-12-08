import PasswordRecovery from "./PasswordRecovery";

export default async function ResetPasswordPage({ searchParams }) {
  const { portal } = await searchParams;
  const signInPath = portal === "admin" ? "/admin" : portal === "staff" ? "/agent" : "/";
  return <PasswordRecovery signInPath={signInPath} />;
}
