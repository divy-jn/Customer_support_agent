import WorkspaceShell from "../components/WorkspaceShell";
import StaffAuthGate from "../components/StaffAuthGate";

export const metadata = {
  title: "Agent Dashboard — Support Team",
  description: "Internal support team dashboard for monitoring, tickets, and analytics.",
};

export default function AgentLayout({ children }) {
  return (
    <StaffAuthGate>
      <WorkspaceShell>{children}</WorkspaceShell>
    </StaffAuthGate>
  );
}
