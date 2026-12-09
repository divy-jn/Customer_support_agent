import WorkspaceShell from "../components/WorkspaceShell";
import StaffAuthGate from "../components/StaffAuthGate";

export const metadata = {
  title: "Tech Admin — Support Team",
  description: "System administration and technical maintenance dashboard.",
};

export default function AdminLayout({ children }) {
  return (
    <StaffAuthGate adminOnly>
      <WorkspaceShell admin>{children}</WorkspaceShell>
    </StaffAuthGate>
  );
}
