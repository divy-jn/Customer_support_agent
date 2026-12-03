import AdminSidebar from "../components/AdminSidebar";
import StaffAuthGate from "../components/StaffAuthGate";

export const metadata = {
  title: "Tech Admin — Support Team",
  description: "System administration and technical maintenance dashboard.",
};

export default function AdminLayout({ children }) {
  return (
    <StaffAuthGate adminOnly>
      <div className="flex min-h-screen flex-col lg:flex-row">
        <AdminSidebar />
        <main className="min-w-0 flex-1 bg-[var(--bg-primary)] lg:ml-64 lg:min-h-screen">
          {children}
        </main>
      </div>
    </StaffAuthGate>
  );
}
