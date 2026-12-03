import AgentSidebar from "../components/Sidebar";
import StaffAuthGate from "../components/StaffAuthGate";

export const metadata = {
  title: "Agent Dashboard — Support Team",
  description: "Internal support team dashboard for monitoring, tickets, and analytics.",
};

export default function AgentLayout({ children }) {
  return (
    <StaffAuthGate>
      <div className="flex min-h-screen flex-col lg:flex-row">
        <AgentSidebar />
        <main className="min-w-0 flex-1 lg:ml-64 lg:min-h-screen">{children}</main>
      </div>
    </StaffAuthGate>
  );
}
