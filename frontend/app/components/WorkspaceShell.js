"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useRef, useState } from "react";
import { getStaffRole, signOut } from "../lib/supabase-auth";
import ThemeToggle from "./ThemeToggle";

const icons = {
  overview: "M3 3h7v7H3zM14 3h7v4h-7zM14 11h7v10h-7zM3 14h7v7H3z",
  chat: "M21 11.5a7.5 7.5 0 0 1-7.5 7.5H5l-3 2v-6a7.5 7.5 0 0 1 7.5-7.5h4A7.5 7.5 0 0 1 21 11.5ZM7 12h8m-8 3h5",
  tickets: "M4 5h16v4a3 3 0 0 0 0 6v4H4v-4a3 3 0 0 0 0-6V5Zm8 3v2m0 4v2",
  customers: "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2m14-6a4 4 0 0 1 4 4v2M9 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8Zm7-8a4 4 0 0 1 0 8",
  products: "m12 2 9 5v10l-9 5-9-5V7l9-5ZM3 7l9 5 9-5m-9 5v10m-4.5-17.5 9 5",
  health: "M3 12h4l2-6 4 12 2-6h6",
  history: "M3 11a9 9 0 1 1 2 7M3 5v6h6m3-4v5l3 2",
  logs: "M5 3h14v18H5zM8 8h8m-8 4h8m-8 4h5",
  knowledge: "M4 5c3-1 6-.5 8 1 2-1.5 5-2 8-1v14c-3-1-6-.5-8 1-2-1.5-5-2-8-1V5Zm8 1v14",
  settings: "M4 6h16M4 12h16M4 18h16M8 4v4m8 2v4m-5 2v4",
  panel: "M3 4h18v16H3zm6 0v16m8-12-3 4 3 4",
  external: "M13 4h7v7m0-7-9 9m8 0v6H5V5h6",
  logout: "M10 4H4v16h6m4-12 4 4-4 4m-5-4h12",
};

function Icon({ name }) {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className="shrink-0">
      <path d={icons[name]} />
    </svg>
  );
}

const staffNavigation = [
  { href: "/agent", label: "Overview", icon: "overview" },
  { href: "/agent/sessions", label: "Live Sessions", icon: "chat" },
  { href: "/agent/history", label: "Chat history", icon: "history" },
  { href: "/agent/tickets", label: "Tickets", icon: "tickets" },
  { href: "/agent/customers", label: "Customers", icon: "customers" },
  { href: "/agent/products", label: "Products", icon: "products" },
];

const adminNavigation = [
  { href: "/admin", label: "System Health", icon: "health" },
  { href: "/admin/logs", label: "Activity Logs", icon: "logs" },
  { href: "/admin/knowledge", label: "Knowledge Base", icon: "knowledge" },
  { href: "/admin/settings", label: "Settings", icon: "settings" },
];

function WorkspaceNavigation({ admin, onNavigate, collapsed = false }) {
  const pathname = usePathname();
  const items = admin ? adminNavigation : staffNavigation;
  const roleName = getStaffRole() === "admin" ? "Administrator" : "Support agent";
  const labelClass = collapsed ? "sr-only" : "";
  const linkClass = collapsed ? "workspace-link justify-center" : "workspace-link";

  return (
    <>
      <nav aria-label={admin ? "Administration" : "Support workspace"} className="grid gap-1">
        {items.map(({ href, label, icon }) => (
          <Link key={href} href={href} aria-current={pathname === href ? "page" : undefined}
            title={collapsed ? label : undefined} onClick={onNavigate} className={linkClass}>
            <Icon name={icon} />
            <span className={labelClass}>{label}</span>
          </Link>
        ))}
      </nav>
      <div className="mt-auto grid gap-1 border-t border-[var(--border-subtle)] pt-3">
        {admin && (
          <Link className={linkClass} href="/agent" title={collapsed ? "Support workspace" : undefined} onClick={onNavigate}>
            <Icon name="overview" /><span className={labelClass}>Support workspace</span>
          </Link>
        )}
        <Link className={linkClass} href="/support" target="_blank" rel="noopener" title={collapsed ? "Customer chat" : undefined} onClick={onNavigate}>
          <Icon name="external" />
          <span className={labelClass}>Customer chat<span className="sr-only"> (opens in a new tab)</span></span>
        </Link>
        <div className={`mt-1 flex items-center gap-2 ${collapsed ? "justify-center" : "justify-between px-2"}`}>
          {!collapsed && <span className="text-xs font-medium text-[var(--text-secondary)]">{roleName}</span>}
          <ThemeToggle />
        </div>
        <button type="button" className={`${linkClass} w-full text-left`} title={collapsed ? "Sign out" : undefined} onClick={() => signOut("staff")}>
          <Icon name="logout" /><span className={labelClass}>Sign out</span>
        </button>
      </div>
    </>
  );
}

export default function WorkspaceShell({ admin = false, children }) {
  const mobileMenu = useRef(null);
  const menuTrigger = useRef(null);
  const [collapsed, setCollapsed] = useState(false);
  const title = admin ? "Administration" : "Support workspace";
  const collapseLabel = collapsed ? "Expand sidebar" : "Collapse sidebar";

  function closeMenu() {
    mobileMenu.current?.close();
  }

  return (
    <div className={`min-h-dvh ${collapsed ? "lg:pl-[64px]" : "lg:pl-[220px]"}`}>
      <a className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-[60] focus:rounded-lg focus:bg-[var(--bg-elevated)] focus:p-3"
        href="#workspace-content">
        Skip to content
      </a>
      <aside className={`fixed inset-y-0 left-0 z-30 hidden flex-col gap-4 overflow-y-auto border-r border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3 lg:flex ${collapsed ? "w-[64px]" : "w-[220px]"}`}>
        <div className={`flex min-h-11 items-center gap-1 ${collapsed ? "justify-center" : "justify-between pl-2"}`}>
          {!collapsed && <span className="auth-wordmark text-[var(--text-primary)]">Support Team</span>}
          <button type="button" aria-label={collapseLabel} title={collapseLabel} aria-expanded={!collapsed}
            className="ui-button ui-button-ghost size-9" onClick={() => setCollapsed((previous) => !previous)}>
            <Icon name="panel" />
          </button>
        </div>
        <WorkspaceNavigation admin={admin} collapsed={collapsed} />
      </aside>
      <header className="workspace-mobile-header sticky top-0 z-30 flex items-center justify-between gap-2 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 lg:hidden">
        <span className="truncate text-sm font-semibold">{title}</span>
        <div className="flex shrink-0 items-center gap-1">
          <ThemeToggle />
          <button type="button" ref={menuTrigger} className="ui-button ui-button-secondary min-h-9 px-3 text-sm"
            aria-haspopup="dialog" onClick={() => mobileMenu.current?.showModal()}>
            Menu
          </button>
        </div>
      </header>
      <dialog ref={mobileMenu} aria-labelledby="workspace-menu-title"
        onClose={() => menuTrigger.current?.focus()}
        className="m-0 h-dvh max-h-dvh w-[min(18rem,90vw)] max-w-none border-r border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-primary)] backdrop:bg-black/40">
        <div className="flex min-h-full flex-col gap-4 p-4">
          <div className="flex items-center justify-between gap-3">
            <h2 id="workspace-menu-title" className="font-semibold">{title}</h2>
            <button type="button" className="ui-button ui-button-secondary min-h-9 px-3 text-sm" onClick={closeMenu}>Close</button>
          </div>
          <WorkspaceNavigation admin={admin} onNavigate={closeMenu} />
        </div>
      </dialog>
      <main id="workspace-content" tabIndex={-1} className="min-w-0">{children}</main>
    </div>
  );
}
